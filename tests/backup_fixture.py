"""Full backup and migration round-trip using only disposable local fixtures."""
import hashlib,http.client,io,json,os,re,shutil,socket,subprocess,time,zipfile
from pathlib import Path

def check_full_backup(context):
    api,expect,request,check,upload=(context[name] for name in ['api','expect','request','check','upload'])
    args,env,site,temporary,cookie,png=(context[name] for name in ['args','env','site','temporary','cookie','png'])
    stop,start=context['stop'],context['start']
    def cli(code,*values):
        result=subprocess.run([args.php,'-c',args.ini,'-r',code,str(site),*values],env=env,capture_output=True,check=True)
        return result.stdout
    expect('/api/studio/backups',status=401)
    expect('/api/studio/backups',status=401,method='POST',data={})
    expect('/api/studio/backups',status=403,method='POST',cookie=cookie,data={},headers={'Origin':'https://other.example'})
    expect('/grace-restore.php',status=404)
    expect('/backup-editor.js',status=401)
    expect('/backup-editor.js',cookie=cookie)
    check('full backup creation, metadata and restore tools are protected',True)
    extra=temporary/'private-data/backup-binary-fixture.bin';extra.write_bytes(os.urandom(5*1024*1024+17));extra_hash=hashlib.sha256(extra.read_bytes()).hexdigest()
    created=api('/api/studio/backups',method='POST',cookie=cookie,data={},status=201)
    check('backup status never exposes configuration secrets',not any(value in json.dumps(created) for value in ['admin_hash','fixture-smtp-password-not-for-export']))
    upload('/api/inquiries',{**context['base'],'kind':'booking'},[],status=503)
    expect('/api/studio/settings',method='PUT',cookie=cookie,data={'city':'Must not change'},status=503)
    expect('/api/studio/login',method='POST',data={'login':context['admin'],'password':context['password']},status=503)
    expect('/api/public')
    check('backup pauses writes and new inquiries while keeping the public catalogue readable',True)
    job=created;appended=False
    for _ in range(300):
        job=api('/api/studio/backups/'+job['id']+'/work',method='POST',cookie=cookie,data={})
        if job['status']=='failed':raise AssertionError(job['error'])
        if job['status']=='ready':break
        archive_file=temporary/'private-data/.grace-backups'/job['id']/'archive.zip'
        if archive_file.exists() and not appended:
            with archive_file.open('ab') as stream:stream.write(b'UNCOMMITTED-WRITE')
            appended=True
    else:raise AssertionError('Backup did not finish')
    url=job['download_url'];expect(url,status=401)
    headers,payload=expect(url,cookie=cookie)
    check('full backup downloads as a private ZIP attachment',headers.get_content_type()=='application/zip' and 'attachment;' in headers.get('Content-Disposition','') and 'no-store' in headers.get('Cache-Control','') and payload[:4]==b'PK\x03\x04')
    _,partial=expect(url,cookie=cookie,headers={'Range':'bytes=0-31'},status=206)
    expect(url,cookie=cookie,headers={'Range':'bytes=999999999999-'},status=416)
    check('backup downloads support resuming by byte range',partial==payload[:32])
    archive=zipfile.ZipFile(io.BytesIO(payload));check('ZIP checksums survive multi-request copying and an interrupted uncommitted write',archive.testzip() is None and appended)
    names=archive.namelist();check('backup archive has no duplicate file names',len(names)==len(set(names)))
    stub=b'<?php http_response_code(404); exit; __halt_compiler();\n'
    manifest=json.loads(archive.read('grace-backup/manifest.php')[len(stub):])
    check('ZIP contains hidden site files, restore tools, configuration and all application tables',all(name in names for name in ['.htaccess','.user.ini','index.php','grace-restore.php','grace-restore-key.php','config.php','grace-backup/original-config.php']) and len(manifest['tables'])>=9 and manifest['config']['admin_login']==context['admin'])
    asset=next(name for name in names if name.endswith('style.css'))
    check('ZIP preserves public asset permissions and keeps recovery secrets private',((archive.getinfo(asset).external_attr>>16)&0o777)==((site/asset).stat().st_mode&0o777) and ((archive.getinfo('config.php').external_attr>>16)&0o777)==0o600 and ((archive.getinfo('grace-restore-key.php').external_attr>>16)&0o777)==0o600)
    check('backup embeds an inactive configuration until new credentials are entered',b"'installed'=>false" in archive.read('config.php') and not any('..' in Path(name).parts or name.startswith('/') for name in names))
    file_record=next(file for file in manifest['files'] if file['path']=='backup-binary-fixture.bin')
    check('private files include exact binary content beyond one processing chunk',hashlib.sha256(archive.read(file_record['payload'])[len(stub):]).hexdigest()==extra_hash)
    check('generated archives and SQLite WAL files never recursively enter the backup',not any('.grace-backup' in file['path'] or file['path'].startswith('grace-models.sqlite') for file in manifest['files']))
    source_data=api('/api/studio/data',cookie=cookie);source_config=(site/'config.php').read_bytes();mail_count=len(context['mail_messages']())
    target_database=None;target_user=None
    db_values={'db_host':args.mysql_host,'db_port':args.mysql_port,'db_name':args.mysql_database,'db_user':args.mysql_user,'db_password':os.environ.get('MYSQL_TEST_PASSWORD','')}
    if args.driver=='mysql':
        suffix=os.urandom(4).hex();target_database='grace_restore_'+suffix;target_user='grace_new_'+suffix
        setup="""define('GRACE_ROOT',$argv[1]);require GRACE_ROOT.'/app/bootstrap.php';$pdo=grace_db();
        $pdo->exec('CREATE DATABASE `'.$argv[2].'` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci');
        $pdo->exec('CREATE USER '.$pdo->quote($argv[3])."@'%' IDENTIFIED BY ".$pdo->quote($argv[4]));
        $pdo->exec('GRANT ALL ON `'.$argv[2].'`.* TO '.$pdo->quote($argv[3])."@'%'");"""
        cli(setup,target_database,target_user,'new-fixture-db-password-123')
    original=temporary/'original-site';new_private=temporary/'restored-private-data'
    try:
        stop();site.rename(original);site.mkdir();archive.extractall(site);start()
        _,page=expect('/grace-restore.php');check('a restored archive opens a Russian recovery form without using the old database','Код восстановления'.encode() in page)
        for route in ['/grace-restore-key.php','/grace-restore-state.php','/grace-backup/manifest.php','/'+file_record['payload']]:
            check('recovery secrets and private payload are not publicly downloadable',request(route)[0] in [403,404])
        key=re.search(r"return '([a-f0-9]+)'",(site/'grace-restore-key.php').read_text()).group(1)
        expect('/grace-restore.php',method='POST',data={'action':'inspect','key':'wrong'},status=403)
        chunk=json.dumps({'action':'inspect','key':'wrong','padding':'X'*32768}).encode()
        with socket.create_connection(('127.0.0.1',context['port']),timeout=10) as connection:
            connection.sendall(('POST /grace-restore.php HTTP/1.1\r\nHost: 127.0.0.1:'+str(context['port'])+'\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n').encode()+format(len(chunk),'x').encode()+b'\r\n'+chunk+b'\r\n0\r\n\r\n')
            response=http.client.HTTPResponse(connection);response.begin();error_body=response.read()
            check('recovery bounds chunked request bodies before decoding unauthenticated JSON',response.status==400 and 'Слишком большой запрос.'.encode() in error_body)
        expect('/grace-restore.php',method='POST',data={'action':'inspect','key':key},headers={'Origin':'https://other.example'},status=403)
        info=api('/grace-restore.php',method='POST',data={'action':'inspect','key':key})
        target={'action':'start','key':key,'data_dir':str(new_private),'site_url':context['origin'],**db_values}
        if args.driver=='mysql':
            expect('/grace-restore.php',method='POST',data=target,status=400)
            check('recovery refuses an existing application database without overwriting it',True)
            target.update(db_name=target_database,db_user=target_user,db_password='new-fixture-db-password-123')
        recovery=api('/grace-restore.php',method='POST',data=target)
        first_part=manifest['parts'][0]['payload'];good_part=archive.read(first_part)
        with (site/first_part).open('ab') as stream:stream.write(b'corrupt')
        for _ in range(30):
            status,_,body=request('/grace-restore.php',method='POST',data={'action':'work','key':key})
            if status==400:break
        else:raise AssertionError('Corrupt database part was accepted')
        check('recovery detects a corrupt database part before publishing the site','Контрольная сумма'.encode() in body and b"'installed'=>false" in (site/'config.php').read_bytes())
        (site/first_part).write_bytes(good_part)
        for _ in range(300):
            recovery=api('/grace-restore.php',method='POST',data={'action':'work','key':key})
            if recovery['status']=='complete':break
        else:raise AssertionError('Recovery did not finish')
        restored=api('/api/studio/data',cookie=cookie)
        check('recovery preserves the admin login cookie and private admin path',recovery['admin_path']==context['admin_path'] and restored['user']['login']==context['admin'])
        for field in ['models','inquiries','news','settings','forms','layout','contacts','documents','page_titles']:
            expected=source_data[field];actual=restored[field]
            if field=='inquiries':expected=sorted(expected,key=lambda row:row['id']);actual=sorted(actual,key=lambda row:row['id'])
            check('recovery preserves '+field,json.dumps(actual,sort_keys=True,ensure_ascii=False)==json.dumps(expected,sort_keys=True,ensure_ascii=False))
        _,private_photo=expect('/api/studio/files/'+context['key'],cookie=cookie)
        _,public_photo=expect(context['photo']['url'])
        check('recovery restores private candidate photographs and public model photographs',private_photo==png and public_photo==png and hashlib.sha256((new_private/'backup-binary-fixture.bin').read_bytes()).hexdigest()==extra_hash)
        check('recovery leaves the source configuration, database and uploads untouched',(original/'config.php').read_bytes()==source_config and (temporary/'private-data/uploads'/context['key']).is_file())
        check('recovery removes its secret key and protected payload after completion',not (site/'grace-restore-key.php').exists() and not (site/'grace-backup').exists() and request('/grace-restore.php')[0]==404)
        check('restored mail is paused until an authenticated admin enables it',api('/api/studio/backups',cookie=cookie)['mail_paused'] is True and len(context['mail_messages']())==mail_count)
        expect('/api/studio/backups/activate-mail',method='POST',data={},status=401)
        api('/api/studio/backups/activate-mail',method='POST',cookie=cookie,data={})
        check('admin can enable mail after migration',api('/api/studio/backups',cookie=cookie)['mail_paused'] is False)
        if args.driver=='mysql':
            current=cli("define('GRACE_ROOT',$argv[1]);require GRACE_ROOT.'/app/bootstrap.php';echo json_encode(['name'=>grace_config()['database']['name'],'user'=>grace_config()['database']['user'],'models'=>count(grace_rows('SELECT id FROM '.grace_table('models')))]);")
            current=json.loads(current);check('recovery uses the new MySQL database name, user and password',current['name']==target_database and current['user']==target_user and current['models']==len(source_data['models']))
    finally:
        stop()
        if site.exists():shutil.rmtree(site)
        original.rename(site);start()
        if target_database:
            cleanup="define('GRACE_ROOT',$argv[1]);require GRACE_ROOT.'/app/bootstrap.php';$pdo=grace_db();$pdo->exec('DROP DATABASE `'.$argv[2].'`');$pdo->exec('DROP USER '.$pdo->quote($argv[3]).\"@'%'\");"
            cli(cleanup,target_database,target_user)
        archive.close()
    cancelled=api('/api/studio/backups',method='POST',cookie=cookie,data={},status=201)
    cancelled=api('/api/studio/backups/'+cancelled['id']+'/cancel',method='POST',cookie=cookie,data={})
    check('cancelling a backup immediately releases the write pause',cancelled['status']=='cancelled')
    api('/api/studio/settings',method='PUT',cookie=cookie,data={'city':source_data['settings']['city']})
    interrupted=api('/api/studio/backups',method='POST',cookie=cookie,data={},status=201)
    cli("define('GRACE_ROOT',$argv[1]);require GRACE_ROOT.'/app/bootstrap.php';$lease=grace_transfer_load(grace_backup_lease_file());$lease['expires']=time()-1;grace_transfer_save(grace_backup_lease_file(),$lease);")
    interrupted=api('/api/studio/backups/'+interrupted['id']+'/work',method='POST',cookie=cookie,data={})
    check('an abandoned backup releases writes and cannot resume an inconsistent snapshot',interrupted['status']=='failed')
    api('/api/studio/settings',method='PUT',cookie=cookie,data={'city':source_data['settings']['city']})
