"""HTTP integration checks against a real Apache/PHP hosting layout.

No packages are required. Pass Apache's module directory and an optional
MySQL fixture connection. Runtime credentials and files stay in a temp dir.
"""
import argparse,base64,hashlib,http.cookiejar,json,os,re,shutil,socket,subprocess,tempfile,time,urllib.error,urllib.parse,urllib.request,sys,shlex,threading,email.parser,email.policy,email.utils
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from mail_fixture import SMTPServer,SMTPHandler

parser=argparse.ArgumentParser()
parser.add_argument('--php',default='php');parser.add_argument('--apache',default='apache2');parser.add_argument('--modules',default='/usr/lib/apache2/modules');parser.add_argument('--ini',default='')
parser.add_argument('--source',default='');parser.add_argument('--upgrade-from',default='');parser.add_argument('--browser',action='store_true');parser.add_argument('--library-path',default='');parser.add_argument('--driver',choices=['sqlite','mysql'],default='sqlite');parser.add_argument('--mysql-host',default='127.0.0.1');parser.add_argument('--mysql-port',default='3306');parser.add_argument('--mysql-database',default='grace_php_test');parser.add_argument('--mysql-user',default='root')
parser.add_argument('--backup',action='store_true')
args=parser.parse_args();root=Path(args.source).resolve() if args.source else Path(__file__).resolve().parents[1]
temporary=Path(tempfile.mkdtemp(prefix='grace-php-'));site=temporary/'site';site.mkdir();runtime=temporary/'apache';runtime.mkdir();(runtime/'locks').mkdir()
mail_directory=runtime/'captured-mail';mail_directory.mkdir()
sendmail_command=' '.join(shlex.quote(value) for value in [sys.executable,str(Path(__file__).resolve().with_name('mail_fixture.py')),str(mail_directory)])
smtp_fixture=SMTPServer(('127.0.0.1',0),SMTPHandler);smtp_fixture.capture_directory=mail_directory
threading.Thread(target=smtp_fixture.serve_forever,daemon=True).start()
def copy_site(source):
    for filename in ['index.php','install.php','.htaccess','.user.ini']:
        shutil.copy2(source/filename,site/filename)
    if (source/'grace-restore.php').is_file():shutil.copy2(source/'grace-restore.php',site/'grace-restore.php')
    for folder in ['app','public','images','fonts']:
        if (source/folder).is_dir():shutil.copytree(source/folder,site/folder,dirs_exist_ok=True)
    for asset in source.iterdir():
        if asset.is_file() and asset.suffix in ['.js','.css','.svg']:shutil.copy2(asset,site/asset.name)
copy_site(Path(args.upgrade_from).resolve() if args.upgrade_from else root)
env=os.environ.copy()
if args.library_path:env['LD_LIBRARY_PATH']=args.library_path+':'+env.get('LD_LIBRARY_PATH','')
with socket.socket() as reserve:reserve.bind(('127.0.0.1',0));port=reserve.getsockname()[1]
origin=f'http://127.0.0.1:{port}'
modules=Path(args.modules)
php_modules=list(modules.glob('libphp*.so'))
assert php_modules,'Apache PHP module is required'
configuration=f'''ServerRoot "{runtime}"
PidFile "{runtime/'server.pid'}"
DefaultRuntimeDir "{runtime}"
Mutex file:{runtime/'locks'} default
Listen 127.0.0.1:{port}
ServerName 127.0.0.1
LoadModule mpm_prefork_module "{modules/'mod_mpm_prefork.so'}"
LoadModule authz_core_module "{modules/'mod_authz_core.so'}"
LoadModule authz_host_module "{modules/'mod_authz_host.so'}"
LoadModule dir_module "{modules/'mod_dir.so'}"
LoadModule mime_module "{modules/'mod_mime.so'}"
LoadModule env_module "{modules/'mod_env.so'}"
LoadModule alias_module "{modules/'mod_alias.so'}"
TypesConfig /etc/mime.types
LoadModule rewrite_module "{modules/'mod_rewrite.so'}"
LoadModule php_module "{php_modules[0]}"
PHPIniDir "{Path(args.ini).parent if args.ini else '/etc/php'}"
php_admin_value sendmail_path "{sendmail_command}"
php_admin_flag display_errors Off
ErrorLog "{runtime/'error.log'}"
LogLevel warn
DocumentRoot "{site}"
<Directory "{site}">
  AllowOverride All
  Require all granted
  Options FollowSymLinks
</Directory>
<FilesMatch "\\.php$">
  SetHandler application/x-httpd-php
</FilesMatch>
DirectoryIndex index.php
StartServers 1
MinSpareServers 1
MaxSpareServers 3
MaxRequestWorkers 8
'''
config_file=runtime/'httpd.conf';config_file.write_text(configuration)
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):return None
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect)
server=None;checks=[]
def start():
    global server
    server=subprocess.Popen([args.apache,'-f',str(config_file),'-DFOREGROUND'],env=env,stdout=(runtime/'stdout.log').open('ab'),stderr=subprocess.STDOUT,start_new_session=True)
    for _ in range(100):
        if server.poll() is not None:raise RuntimeError('Apache failed: '+(runtime/'stdout.log').read_text()+'\n'+((runtime/'error.log').read_text() if (runtime/'error.log').exists() else ''))
        try:
            with socket.create_connection(('127.0.0.1',port),timeout=.2):return
        except OSError:time.sleep(.05)
    raise RuntimeError('Apache did not start')
def stop():
    global server
    if server and server.poll() is None:server.terminate();server.wait(timeout=10)
def request(path,method='GET',data=None,cookie=None,headers=None):
    supplied={'Origin':origin,**(headers or {})}
    if cookie:supplied['Cookie']=cookie
    if isinstance(data,dict):data=json.dumps(data,ensure_ascii=False).encode();supplied['Content-Type']='application/json'
    req=urllib.request.Request(origin+path,data=data,method=method,headers=supplied)
    try:response=opener.open(req,timeout=15)
    except urllib.error.HTTPError as error:response=error
    body=response.read();return response.code,response.headers,body
def check(name,condition):
    if not condition:raise AssertionError(name)
    checks.append(name);print('PASS '+name,flush=True)
def expect(path,status=200,**kwargs):
    actual,headers,body=request(path,**kwargs)
    if actual!=status:raise AssertionError(f'{path}: expected {status}, got {actual}: '+body[:2000].decode(errors='replace'))
    return headers,body
def api(path,**kwargs):
    _,body=expect(path,**kwargs);return json.loads(body)
def multipart(fields,files=()):
    boundary='----GraceTests'+os.urandom(10).hex();parts=[]
    for key,value in fields.items():parts.extend([f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()])
    for key,name,mime,content in files:parts.extend([f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"; filename="{name}"\r\nContent-Type: {mime}\r\n\r\n'.encode(),content,b'\r\n'])
    parts.append(f'--{boundary}--\r\n'.encode());return b''.join(parts),{'Content-Type':'multipart/form-data; boundary='+boundary}
def upload(path,fields,files,cookie=None,status=201):
    body,headers=multipart(fields,files);return api(path,status=status,method='POST',data=body,headers=headers,cookie=cookie)
def mail_messages():
    return [email.parser.BytesParser(policy=email.policy.default).parsebytes(file.read_bytes()) for file in sorted(mail_directory.glob('*.eml'))]
def mail_recipients():
    return [address for file in mail_directory.glob('*.eml') for address in json.loads(file.with_suffix('.json').read_text())['recipients']]
def set_mail(options):
    code="define('GRACE_ROOT',$argv[1]); require GRACE_ROOT.'/app/bootstrap.php'; $config=grace_config(); $config['mail']=json_decode(stream_get_contents(STDIN),true,64,JSON_THROW_ON_ERROR); grace_atomic_php(GRACE_ROOT.'/config.php',$config);"
    subprocess.run([args.php,'-c',args.ini,'-r',code,str(site)],input=json.dumps(options).encode(),env=env,capture_output=True,check=True)
password='php-fixture-password-123';admin='gracemodels'
png=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Z34sAAAAASUVORK5CYII=')
try:
    start()
    expect('/api/public',status=503)
    _,installer=expect('/install.php');check('installer shows Grace Models',b'Grace Models' in installer)
    key_text=(site/'install-key.php').read_text();key=re.search(r"return '([a-f0-9]+)'",key_text).group(1)
    check('installation key cannot be fetched',request('/install-key.php')[0] in [403,404])
    fields={'install_key':'incorrect','admin_login':admin,'admin_password':password,'admin_password_repeat':password,'agency_name':'Grace Models','site_url':origin,'db_driver':args.driver,'db_prefix':'test_'+os.urandom(4).hex()+'_','data_dir':str(temporary/'private-data'),'demo_mode':'on','db_host':args.mysql_host,'db_port':args.mysql_port,'db_name':args.mysql_database,'db_user':args.mysql_user,'db_password':os.environ.get('MYSQL_TEST_PASSWORD','')}
    def installation(fields):return request('/install.php',method='POST',data=urllib.parse.urlencode(fields).encode(),headers={'Content-Type':'application/x-www-form-urlencoded'})
    check('installer rejects wrong ownership key',installation(fields)[0]==403)
    fields['install_key']=key;code,headers,body=installation(fields)
    if code!=303:raise AssertionError('Installation failed: '+str(code)+' '+body[:3000].decode(errors='replace')+'\n'+(runtime/'error.log').read_text())
    admin_path=headers['Location'];check('admin address is individually generated',bool(re.fullmatch(r'/s/[a-f0-9]{24}',admin_path)))
    if args.upgrade_from:
        before=api('/api/public');saved_config=(site/'config.php').read_bytes()
        previous_headers,_=expect('/api/studio/login',method='POST',data={'login':admin,'password':password})
        previous_cookie=previous_headers['Set-Cookie'].split(';')[0]
        prior_layout=None;prior_form=None
        if 'layout' in before:
            prior_layout=json.loads(json.dumps(api('/api/studio/data',cookie=previous_cookie)['layout']))
            renamed_board=next(item for item in prior_layout['navigation'] if item['id']=='nav-models');renamed_board['label']='Основной борд'
            if 'label_en' in renamed_board:renamed_board['label_en']='Main board'
            prior_layout['footer']=[block for block in prior_layout['footer'] if block['id']!='footer-models']
            api('/api/studio/layout',method='PUT',cookie=previous_cookie,data={'navigation':prior_layout['navigation'],'footer':prior_layout['footer'],'expected_version':prior_layout['version']})
            prior_layout=api('/api/studio/data',cookie=previous_cookie)['layout']
        if 'forms' in before:
            restore_form=before['forms']['application']
            edited_form=json.loads(json.dumps(restore_form));edited_form['title']='Анкета кандидата'
            hair_field=next(field for field in edited_form['fields'] if field['key']=='hair')
            hair_field.update(label='Волосы кандидата',help='Выберите ваш цвет',required=True,full=True)
            eye_field=next(field for field in edited_form['fields'] if field['key']=='eyes');eye_field['visible']=False
            edited_form['fields'].remove(eye_field);edited_form['fields'].insert(0,eye_field)
            edited_form['fields'].append({'key':'custom_upgrade','type':'select','label':'Опыт','visible':True,'required':False,'options':[['Нет опыта','Нет опыта'],['Есть опыт','Есть опыт']]})
            prior_form=api('/api/studio/forms/application',method='PUT',cookie=previous_cookie,data={'config':edited_form,'expected_version':restore_form['version']})
        consent_match=re.search(r"const GRACE_CONSENT_VERSION = '([^']+)'",(site/'app/bootstrap.php').read_text());legacy_version=consent_match.group(1) if consent_match else '2026-11-21'
        legacy=upload('/api/inquiries',{'kind':'booking','name':'Legacy inquiry','email':'legacy@example.test','phone':'+70000000000','consent':'yes','consent_version':legacy_version},[])
        previous=next(i for i in api('/api/studio/data',cookie=previous_cookie)['inquiries'] if i['id']==legacy['id'])
        copy_site(root)
        after=api('/api/studio/data',cookie=previous_cookie)
        check('upgrade preserves the active login and all models',[m['id'] for m in after['models']]==[m['id'] for m in before['models']])
        old=next(i for i in after['inquiries'] if i['id']==legacy['id'])
        check('upgrade preserves the exact consent evidence of old inquiries',old['consent'] and old['consent_version']==previous.get('consent_version','') and old['consent_at']==previous.get('consent_at',''))
        check('upgrade adds candidate fields without inventing data',old['telegram']=='' and old['birth_date']=='' and old['bust'] is None and old['file_link']=='')
        check('upgrade preserves hosting credentials and admin URL',(site/'config.php').read_bytes()==saved_config)
        check('new fields appear after automatic migration',all('bust_cup' in m for m in after['models']))
        check('upgrade preserves prior minor confirmations and custom answers',old['guardian_consent']==previous.get('guardian_consent') and old['custom_data']==previous.get('custom_data',[]))
        if prior_layout:
            migrated=after['layout']
            check('locale migration preserves edited navigation and removed footer blocks',[item['id'] for item in migrated['navigation']]==[item['id'] for item in prior_layout['navigation']] and [block['id'] for block in migrated['footer']]==[block['id'] for block in prior_layout['footer']] and migrated['navigation'][0]['label']=='Основной борд')
            check('existing board rename becomes both Russian and English page titles',after['page_titles']['ru']['main']=='Основной борд' and after['page_titles']['en']['main']=='Main board')
            if not prior_layout.get('locale_schema'):
                check('locale migration invalidates old editor revisions',migrated['version']!=prior_layout['version'])
            else:
                check('already localized layouts keep their editor revisions',migrated['version']==prior_layout['version'])
        if prior_form:
            current_form=after['forms']['application']
            def without_colour_choices(form):
                result=json.loads(json.dumps(form))
                for field in result['fields']:
                    if field['key'] in ['hair','eyes']:field.pop('options',None)
                return result
            check('new colour lists preserve edited labels, order, visibility, required flags and custom questions',without_colour_choices(current_form)==without_colour_choices(prior_form))
            choices={field['key']:dict(field['options']) for field in current_form['fields'] if field['key'] in ['hair','eyes']}
            check('existing saved forms receive new colour choices without resaving','strawberry_blonde' in choices['hair'] and 'white' in choices['hair'] and 'blue_green' in choices['eyes'] and 'heterochromia' in choices['eyes'])
            api('/api/studio/forms/application',method='PUT',cookie=previous_cookie,data={'config':restore_form,'expected_version':current_form['version']})
        api('/api/studio/inquiries/'+legacy['id'],method='DELETE',cookie=previous_cookie)
        for captured in mail_directory.glob('*.eml'):captured.unlink()
        # The migration fixture is separate from the later submission-limit tests.
        # Clear only its inquiry counter in this disposable local test database.
        reset_code="define('GRACE_ROOT',$argv[1]); require GRACE_ROOT.'/app/bootstrap.php'; grace_query('DELETE FROM '.grace_table('request_limits').' WHERE limiter_key LIKE ?',['inquiry:%']);"
        subprocess.run([args.php,'-c',args.ini,'-r',reset_code,str(site)],env=env,capture_output=True,check=True)
    check('installer locks after setup',request('/install.php')[0]==404)
    check('private files are outside document root',(temporary/'private-data').is_dir() and not (site/'private-data').exists())
    public=api('/api/public');check('Grace Models name and demo catalogue load',public['settings']['name']=='Grace Models' and len(public['models'])==12)
    check('numeric model parameters remain numeric',isinstance(public['models'][0]['shoe'],int))
    if args.browser:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as automation:
            browser=automation.chromium.launch(headless=True,executable_path=shutil.which('chromium'),args=['--no-sandbox'])
            page=browser.new_page(viewport={'width':1440,'height':1000})
            errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
            page.goto(origin,wait_until='domcontentloaded');page.wait_for_selector('.hero-wordmark');page.locator('[data-cookie-choice=necessary]').click()
            page.evaluate('() => document.fonts.ready')
            check('desktop Grace Models branding',page.locator('.hero-wordmark img').get_attribute('alt')=='Grace Models')
            check('desktop has no horizontal overflow',page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'))
            page.screenshot(path=str(temporary/'desktop.png'))
            page.goto(origin+'/models',wait_until='domcontentloaded');page.wait_for_selector('.model-card')
            page.locator('#model-search').fill('alina');check('browser model search works',page.locator('.model-card').count()==1)
            page.locator('.reset-filters').first.click();page.locator('[data-category="new"]').click();check('browser category filters work',page.locator('.model-card').count()==4)
            page.locator('.model-card a').first.click();page.wait_for_selector('.profile-details')
            page.locator('[data-lightbox]').first.click();check('portfolio lightbox opens',page.locator('#lightbox').evaluate('(element)=>element.open'))
            page.locator('.lightbox-close').click()
            page.set_viewport_size({'width':375,'height':812});page.goto(origin,wait_until='domcontentloaded');page.wait_for_selector('.hero-wordmark');page.evaluate('() => document.fonts.ready')
            check('mobile has no horizontal overflow',page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'))
            page.screenshot(path=str(temporary/'mobile.png'))
            page.locator('.menu-toggle').click();check('mobile menu opens',page.locator('.menu-toggle').get_attribute('aria-expanded')=='true')
            page.goto(origin+'/booking',wait_until='domcontentloaded');page.wait_for_selector('#inquiry-form')
            page.locator('#form-name').fill('Browser fixture');page.locator('#form-email').fill('browser@example.test');page.locator('#form-phone').fill('+70000000000');page.locator('input[name="consent"]').check()
            with page.expect_response(lambda response:response.url.endswith('/api/inquiries') and response.request.method=='POST') as submitted:
                page.locator('#inquiry-form button[type=submit]').click()
            booking_id=submitted.value.json()['id'];page.wait_for_selector('.form-success');check('browser booking form reaches PHP',True)
            page.goto(origin+admin_path,wait_until='domcontentloaded');page.locator('#login').fill(admin);page.locator('#password').fill(password);page.locator('#login-form button[type=submit]').click();page.wait_for_selector('.studio-layout')
            check('browser password login works','Grace Models' in page.locator('.studio-logo').inner_text())
            status=page.evaluate("async id => (await fetch('/api/studio/inquiries/'+id,{method:'DELETE'})).status",booking_id);check('browser test inquiry is removed',status==200)
            page.locator('[data-tab="models"]').first.click();page.locator('[data-new-model]').first.click();page.wait_for_selector('#model-form')
            page.locator('#edit-name').fill('Browser Test');page.locator('[data-editor-tab="photos"]').click()
            fixture=temporary/'browser-photo.png';fixture.write_bytes(png);page.locator('#model-photo-upload').set_input_files(str(fixture));page.wait_for_function("document.querySelector('#photo-progress').textContent.includes('загружены')")
            page.locator('[data-editor-tab="publication"]').click();page.locator('input[name="published"]').check();page.locator('#model-form button[type=submit]').click();page.wait_for_selector('#editor',state='hidden')
            row=page.locator('#model-rows tr[data-model]').filter(has_text='Browser Test');check('browser photo and profile editor save',row.count()==1)
            row.click();page.locator('[data-editor-tab="publication"]').click();page.once('dialog',lambda dialog:dialog.accept());page.locator('[data-delete-model]').click();page.wait_for_selector('#editor',state='hidden')
            check('browser profile deletion works',page.locator('#model-rows tr[data-model]').filter(has_text='Browser Test').count()==0)
            page.locator('#logout-admin').click();page.wait_for_selector('#login-form');check('browser logout returns to login',True)
            check('browser has no JavaScript exceptions',not errors)
            browser.close()
    for path in ['/models','/models/alina','/about','/contacts','/become-a-model','/booking','/news','/']:
        _,page=expect(path);check('public route '+path,b'Grace Models' in page and b'FORMA' not in page)
    _,legal=expect('/consent');legal_text=legal.decode()
    check('full consent names the operator, address and withdrawal email',all(value in legal_text for value in ['7706548391','1047796616471','Брестская','info@grace-models.ru','10 (десяти) рабочих дней','3 (трех) лет','бронирование','grace-models.ru']))
    _,policy=expect('/privacy');check('privacy policy is separate from consent','Политика конфиденциальности'.encode() in policy and b'href="/consent"' in policy)
    _,cookies=expect('/cookies');check('cookie policy explains actual cookies and local storage',all(value in cookies.decode() for value in ['grace_cookie_choice','grace_models_admin','forma-language','forma-shortlist','Настройки cookie']))
    for path in ['/cookies.js','/cookies.css','/model-options.js','/legal.css','/images/grace-models-logo-original.jpg','/form-fields.js','/site-locale.js','/chrome.css']:expect(path)
    check('new public assets are accessible',True)
    for path in ['/config.php','/app/bootstrap.php','/app/seed.json','/app/mail.php','/app/site-editor.php','/tools/send-notifications.php','/public/admin.html','/.git/config','/backup/data.json']:
        check('blocked '+path,request(path)[0] in [403,404])
    expect('/api/studio/data',status=401);expect('/admin.js',status=401);expect('/site-editor.js',status=401);expect('/api/studio/documents/consent',method='PUT',data={'title':'Unauthorized'},status=401)
    _,login_page=expect(admin_path);check('hidden page displays password login',b'login-form' in login_page)
    check('login page includes company requisites and consent link',all(value in login_page.decode() for value in ['7706548391','1047796616471','Брестская','info@grace-models.ru','href="/privacy"','href="/consent"']))
    expect('/api/studio/login',status=401,method='POST',data={'login':admin,'password':'incorrect'})
    headers,_=expect('/api/studio/login',method='POST',data={'login':admin,'password':password})
    cookie=headers['Set-Cookie'].split(';')[0]
    check('persistent HttpOnly cookie is issued','HttpOnly' in headers['Set-Cookie'] and 'Max-Age=34560000' in headers['Set-Cookie'] and 'SameSite=Lax' in headers['Set-Cookie'])
    headers,_=expect('/api/studio/data',cookie=cookie);check('cookie is renewed on access','Max-Age=34560000' in headers['Set-Cookie'])
    data=api('/api/studio/data',cookie=cookie);check('admin data and login are accessible',data['user']['login']==admin and len(data['models'])==12)
    https_origin=origin.replace('http://','https://',1)
    original_config=(site/'config.php').read_bytes()
    secure_headers,_=expect('/api/studio/login',method='POST',data={'login':admin,'password':password},headers={'Origin':https_origin})
    secure_cookie=secure_headers['Set-Cookie'].split(';')[0]
    check('HTTPS login works after an HTTP installation','secure' in secure_headers['Set-Cookie'].lower() and 'HttpOnly' in secure_headers['Set-Cookie'])
    check('successful HTTPS login updates only the saved scheme',(site/'config.php').read_bytes()==original_config.replace(origin.encode(),https_origin.encode(),1))
    renewed,_=expect('/api/studio/data',cookie=secure_cookie,headers={'Origin':''})
    check('HTTPS remains secure when proxy requests omit Origin','secure' in renewed['Set-Cookie'].lower())
    expect('/api/studio/login',method='POST',data={'login':admin,'password':password},headers={'Origin':origin},status=403)
    expect('/api/studio/login',method='POST',data={'login':admin,'password':password},headers={'Origin':https_origin,'Sec-Fetch-Site':'cross-site'},status=403)
    expect('/api/studio/login',method='POST',data={'login':admin,'password':password},headers={'Origin':'https://evil.example','X-Forwarded-Proto':'https'},status=403)
    check('TLS support still rejects downgrade and foreign origins',True)
    (site/'config.php').write_bytes(original_config)
    draft={**public['models'][0],'slug':'php-test-model','name':'Алёна Смирнова','bust_cup':'C','hair':'light_brown','eyes':'hazel','published':False,'demo':False}
    created=api('/api/studio/models',method='POST',data=draft,cookie=cookie,status=201);model_id=created['id']
    check('drafts are hidden from visitors',not any(m['id']==model_id for m in api('/api/public')['models']))
    draft['published']=True;api('/api/studio/models/'+model_id,method='PUT',data=draft,cookie=cookie)
    check('published model is visible',any(m['id']==model_id for m in api('/api/public')['models']))
    expect('/api/studio/models',method='POST',data=draft,cookie=cookie,status=409)
    invalid={**draft,'slug':'bad-model','height':999};expect('/api/studio/models',method='POST',data=invalid,cookie=cookie,status=400)
    expect('/api/studio/models',method='POST',data={**draft,'slug':'invalid-cup','bust_cup':'ZZ'},cookie=cookie,status=400)
    photo=upload('/api/studio/upload',{},[('file','portrait.png','image/png',png)],cookie)
    _,image=expect(photo['url']);check('uploaded image is served correctly',image==png)
    original_settings=api('/api/public')['settings']
    api('/api/studio/settings',method='PUT',cookie=cookie,data={'about_image':photo['url'],'logo_url':photo['url']})
    revised_settings=api('/api/public')
    check('about image and logo can be changed independently of home photos',revised_settings['settings']['about_image']==photo['url'] and revised_settings['settings']['hero_image']==original_settings['hero_image'] and photo['url'] in revised_settings['chrome']['logo'])
    api('/api/studio/settings',method='PUT',cookie=cookie,data={'logo_url':'/images/grace-models-logo-original.jpg'})
    upload('/api/studio/upload',{},[('file','evil.jpg','image/jpeg',b'<?php echo 1;')],cookie,status=400)
    draft['cover']=photo['url'];draft['gallery']=[photo['url']];api('/api/studio/models/'+model_id,method='PUT',data=draft,cookie=cookie)
    stored=next(m for m in api('/api/public')['models'] if m['id']==model_id);check('gallery changes persist',stored['cover']==photo['url'] and stored['gallery']==[photo['url']])
    check('cup, hair, eyes and full name persist independently',stored['bust_cup']=='C' and stored['hair']=='light_brown' and stored['eyes']=='hazel' and stored['name']=='Алёна Смирнова' and stored['bust']==draft['bust'])
    appearance={field['key']:field['options'] for field in api('/api/public')['forms']['application']['fields'] if field['key'] in ['hair','eyes']}
    for key,choices in appearance.items():
        for value,title in choices:
            api('/api/studio/models/'+model_id,method='PUT',data={**draft,key:value},cookie=cookie)
            saved=next(model for model in api('/api/public')['models'] if model['id']==model_id)
            if saved[key]!=value:raise AssertionError('Colour changed during model save: '+key+' '+value)
    api('/api/studio/models/'+model_id,method='PUT',data=draft,cookie=cookie)
    check('every screenshot colour and every legacy colour round-trips through the database',True)
    base={'name':'Тестовая заявка','email':'fixture@example.test','phone':'+70000000000','consent':'yes','consent_version':api('/api/public')['documents']['consent']['version'],'message':'Проверка PHP'}
    upload('/api/inquiries',{**base,'kind':'booking','consent':'no'},[],status=400)
    upload('/api/inquiries',{**base,'kind':'booking','consent_version':'outdated'},[],status=409)
    check('server rejects absent consent and outdated consent text',not api('/api/studio/data',cookie=cookie)['inquiries'])
    booking=upload('/api/inquiries',{**base,'kind':'booking','model_id':model_id,'company':'Fixture Brand','shooting_date':'2026-12-01'},[])
    candidate_fields={**base,'kind':'application','age':'14','guardian_consent':'yes','city':'Тест','telegram':'@fixture_candidate','height':'177','bust':'84','bust_cup':'B','waist':'61','hips':'90','shoe':'39','hair':'strawberry_blonde','eyes':'blue_green','file_link':'https://files.example.test/portfolio'}
    colour_code="""define('GRACE_ROOT',$argv[1]); require GRACE_ROOT.'/app/bootstrap.php';
    $base=json_decode(stream_get_contents(STDIN),true,64,JSON_THROW_ON_ERROR);$count=0;
    foreach (grace_appearance_options() as $key=>$choices) foreach ($choices as [$value,$label]) {
        $input=[...$base,$key=>$value];$application=grace_application_data($input);$form=grace_form_submission('application',$input,[]);
        $rows=array_column(grace_mail_rows([...$input,...$application,...$form,'id'=>'colour-fixture','created_at'=>grace_now()]),1,0);
        if ($application[$key]!==$value || $rows[$key==='hair'?'Цвет волос':'Цвет глаз']!==$label) throw new RuntimeException('Colour lost from candidate or mail: '.$value);
        $count++;
    } echo json_encode(['cases'=>$count]);"""
    colour_result=subprocess.run([args.php,'-c',args.ini,'-r',colour_code,str(site)],input=json.dumps(candidate_fields).encode(),env=env,capture_output=True,check=True)
    check('all colours pass saved-form validation and retain their Russian labels in full emails',json.loads(colour_result.stdout)['cases']==sum(map(len,appearance.values())))
    for required in ['name','city','telegram','age','phone','email','consent','guardian_consent']:
        upload('/api/inquiries',{**candidate_fields,required:''},[],status=400)
    for invalid in [{'age':'13'},{'age':'14.5'},{'shoe':'999'},{'hair':'unknown'},{'eyes':'unknown'},{'file_link':'javascript:alert(1)'}]:
        upload('/api/inquiries',{**candidate_fields,**invalid},[],status=400)
    upload('/api/inquiries',candidate_fields,[('photos[]','too-large.png','image/png',b'X'*(3*1024*1024+1))],status=400)
    check('candidate required fields, age and photo limit are enforced on server',len(api('/api/studio/data',cookie=cookie)['inquiries'])==1)
    check('booking email goes only to the booking mailbox',mail_recipients()==['gracemodelsmoscow@gmail.com'] and len(mail_messages())==1)
    booking_message=mail_messages()[0]
    check('mail uses the agency sender and replies go to the applicant',email.utils.parseaddr(str(booking_message['From']))[1]=='info@grace-models.ru' and email.utils.parseaddr(str(booking_message['Reply-To']))[1]==base['email'])
    booking_text='\n'.join(part.get_content() for part in booking_message.walk() if part.get_content_type()=='text/plain')
    check('booking email contains the complete submitted form',all(value in booking_text for value in [base['name'],base['email'],base['phone'],base['message'],draft['name'],'Бренд / компания: Fixture Brand','Дата съёмки: 2026-12-01']))
    obsolete_job="""define('GRACE_ROOT',$argv[1]); require GRACE_ROOT.'/app/bootstrap.php';
    $id=grace_id();grace_insert('mail_queue',['id'=>$id,'dedupe_key'=>hash('sha256',$argv[2].':info@grace-models.ru'),'inquiry_id'=>$argv[2],'recipient'=>'info@grace-models.ru','status'=>'pending','attempts'=>0,'next_attempt_at'=>0,'locked_until'=>0,'last_error'=>'','created_at'=>grace_now(),'sent_at'=>'']);
    $result=grace_process_mail(4,$argv[2]);echo json_encode(['result'=>$result,'job'=>grace_first('SELECT status FROM '.grace_table('mail_queue').' WHERE id=?',[$id])]);"""
    obsolete_result=subprocess.run([args.php,'-c',args.ini,'-r',obsolete_job,str(site),booking['id']],env=env,capture_output=True,check=True)
    obsolete_data=json.loads(obsolete_result.stdout)
    check('pending booking copies to a removed address are cancelled without another email',obsolete_data['result']=={'sent':0,'failed':0} and obsolete_data['job']['status']=='cancelled' and len(mail_messages())==1)
    (mail_directory/'fail').write_text('fixture')
    application=upload('/api/inquiries',candidate_fields,[('photos[]','front.png','image/png',png),('photos[]','profile.png','image/png',png)])
    received=api('/api/studio/data',cookie=cookie)['inquiries'];candidate=next(i for i in received if i['id']==application['id'])
    check('booking and candidate inquiries are stored',len(received)==2 and len(candidate['attachments'])==2)
    check('14-year-old candidate has all form fields saved',candidate['age']==14 and candidate['birth_date']=='' and candidate['telegram']=='@fixture_candidate' and all(candidate[key]==int(candidate_fields[key]) for key in ['height','bust','waist','hips','shoe']) and all(candidate[key]==candidate_fields[key] for key in ['bust_cup','hair','eyes','file_link']))
    check('mail failure preserves the accepted application and all attachments',len(candidate['notifications'])==4 and all(mail['status']=='retry' for mail in candidate['notifications']) and len(mail_messages())==1)
    set_mail({'transport':'smtp','host':'127.0.0.1','port':smtp_fixture.server_address[1],'encryption':'none','password':'fixture-smtp-password-not-for-export'})
    result=api('/api/studio/notifications/'+application['id']+'/retry',method='POST',cookie=cookie,data={})
    check('SMTP DATA rejection keeps all four recipients retryable',result['sent']==0 and result['failed']==4 and len(mail_messages())==1 and all(mail['status']=='retry' for mail in next(i for i in api('/api/studio/data',cookie=cookie)['inquiries'] if i['id']==application['id'])['notifications']))
    (mail_directory/'fail').unlink()
    (mail_directory/'reject-recipients').write_text('gracemodelsmail@gmail.com')
    result=api('/api/studio/notifications/'+application['id']+'/retry',method='POST',cookie=cookie,data={})
    partially_sent=next(i for i in api('/api/studio/data',cookie=cookie)['inquiries'] if i['id']==application['id'])
    check('one rejected SMTP recipient does not prevent the other three from receiving the full application',result['sent']==3 and result['failed']==1 and sum(mail['status']=='sent' for mail in partially_sent['notifications'])==3 and next(mail for mail in partially_sent['notifications'] if mail['recipient']=='gracemodelsmail@gmail.com')['status']=='retry')
    # Reproduce a legacy inquiry with a missing outbox entry; viewing it must
    # reveal the missing address without scheduling any historical email.
    delete_job="define('GRACE_ROOT',$argv[1]); require GRACE_ROOT.'/app/bootstrap.php'; grace_query('DELETE FROM '.grace_table('mail_queue').' WHERE inquiry_id=? AND recipient=?',[$argv[2],'gracemodelsmail@gmail.com']);"
    subprocess.run([args.php,'-c',args.ini,'-r',delete_job,str(site),application['id']],env=env,capture_output=True,check=True)
    count=len(mail_messages());incomplete=next(i for i in api('/api/studio/data',cookie=cookie)['inquiries'] if i['id']==application['id'])
    check('admin exposes a missing recipient without automatically resending old inquiries',len(incomplete['notifications'])==4 and next(mail for mail in incomplete['notifications'] if mail['recipient']=='gracemodelsmail@gmail.com')['status']=='missing' and len(mail_messages())==count)
    (mail_directory/'reject-recipients').unlink()
    def retry_missing(_):return api('/api/studio/notifications/'+application['id']+'/retry',method='POST',cookie=cookie,data={})
    with ThreadPoolExecutor(max_workers=2) as pool:retry_results=list(pool.map(retry_missing,range(2)))
    check('concurrent manual retries repair missing recipients and never duplicate accepted recipients',sum(result['sent'] for result in retry_results)==1 and sum(result['failed'] for result in retry_results)==0 and len(mail_messages())==count+1)
    application_messages=[message for message in mail_messages() if 'Анкета модели' in str(message['Subject'])]
    candidate_recipients=mail_recipients().copy();candidate_recipients.remove('gracemodelsmoscow@gmail.com')
    check('full candidate mail reaches all four required recipients exactly once',sorted(candidate_recipients)==sorted(['info@grace-models.com','gracemodelsmail@gmail.com','gracemodelsmoscow@gmail.com','info@grace-models.ru']))
    for message in application_messages:
        text='\n'.join(part.get_content() for part in message.walk() if part.get_content_type()=='text/plain')
        check('candidate email includes all fields and original photos',all(value in text for value in ['Ник в Телеграм: @fixture_candidate','Город: Тест','Рост, см: 177','Обхват груди, см: 84','Бюст — чашка: B','Талия, см: 61','Бёдра, см: 90','Размер обуви: 39','Цвет волос: Клубничный блонд','Цвет глаз: Голубо-зелёные','Возраст, полных лет: 14','Отметка для кандидата до 18 лет:',candidate_fields['file_link'],base['message'],base['email'],base['phone']]) and sorted(part.get_filename() for part in message.iter_attachments())==['front.png','profile.png'] and all(part.get_payload(decode=True)==png for part in message.iter_attachments()))
    count=len(mail_messages());api('/api/studio/notifications/'+application['id']+'/retry',method='POST',cookie=cookie,data={})
    check('retry does not resend already accepted messages',len(mail_messages())==count)
    private=api('/api/studio/data',cookie=cookie);delivered=next(i for i in private['inquiries'] if i['id']==application['id'])
    check('private inbox reports successful mail handoff',all(mail['status']=='sent' and mail['sent_at'] for mail in delivered['notifications']))
    set_mail({'transport':'mail','password':'fixture-smtp-password-not-for-export'})
    for age in [15,16,17]:
        prior_messages=len(mail_messages())
        values={**base,'kind':'application','city':'Тест','telegram':'@fixture_candidate','age':str(age),'guardian_consent':'yes'}
        accepted=upload('/api/inquiries',values,[])
        stored_candidate=next(i for i in api('/api/studio/data',cookie=cookie)['inquiries'] if i['id']==accepted['id'])
        check('candidate age '+str(age)+' is accepted without optional measurements',stored_candidate['age']==age and stored_candidate['height'] is None and stored_candidate['bust'] is None)
        if age==15:
            new_message=next(message for message in mail_messages() if 'Анкета модели' in str(message['Subject']) and str(message['Message-ID']) not in [str(old['Message-ID']) for old in application_messages])
            to_addresses=[address.lower() for _,address in email.utils.getaddresses(new_message.get_all('To',[]))]
            check('PHP mail transfers the application once with all four To recipients',len(mail_messages())==prior_messages+1 and sorted(to_addresses)==sorted(['info@grace-models.com','info@grace-models.ru','gracemodelsmail@gmail.com','gracemodelsmoscow@gmail.com']) and len(stored_candidate['notifications'])==4 and all(mail['status']=='sent' for mail in stored_candidate['notifications']))
        api('/api/studio/inquiries/'+accepted['id'],method='DELETE',cookie=cookie)
    check('consent version and acceptance time are recorded',all(i['consent'] and i['consent_version']==base['consent_version'] and i['consent_at']==i['created_at'] for i in received))
    api('/api/studio/settings',method='PUT',data={'applications_enabled':False},cookie=cookie)
    check('applications setting is a stored boolean',api('/api/public')['settings']['applications_enabled'] is False)
    upload('/api/inquiries',{**base,'kind':'application','age':'21','height':'177'},[],status=403)
    off_booking=upload('/api/inquiries',{**base,'kind':'booking'},[])
    api('/api/studio/inquiries/'+off_booking['id'],method='DELETE',cookie=cookie)
    check('closed applications block candidates but keep bookings working',len(api('/api/studio/data',cookie=cookie)['inquiries'])==2)
    api('/api/studio/settings',method='PUT',data={'applications_enabled':True},cookie=cookie)
    check('applications can be enabled again',api('/api/public')['settings']['applications_enabled'] is True)
    check('minor confirmation and timestamp are stored',candidate['guardian_consent'] is True and bool(candidate['guardian_consent_at']) and bool(candidate['custom_data']['guardian_label']))
    upload('/api/inquiries',{**candidate_fields,'guardian_consent':''},[],status=400)
    editor=api('/api/studio/data',cookie=cookie);original_forms=editor['forms']
    for resource in ['forms/application','layout','contacts']:
        expect('/api/studio/'+resource,method='PUT',data={},status=401)
    application_config=json.loads(json.dumps(original_forms['application']))
    application_config['title']='Анкета из редактора'
    application_config['fields'].append({'key':'custom_experience','label':'Опыт работы','type':'textarea','visible':True,'required':True,'full':True,'placeholder':'Расскажите','help':'','options':[]})
    updated_form=api('/api/studio/forms/application',method='PUT',cookie=cookie,data={'config':application_config,'expected_version':original_forms['application']['version']})
    check('form editor publishes headings, required custom fields and field order',api('/api/public')['forms']['application']['title']=='Анкета из редактора' and updated_form['fields'][-1]['key']=='custom_experience')
    expect('/api/studio/forms/application',method='PUT',cookie=cookie,data={'config':application_config,'expected_version':original_forms['application']['version']},status=409)
    no_age={**updated_form,'fields':[field for field in updated_form['fields'] if field['key']!='age']}
    expect('/api/studio/forms/application',method='PUT',cookie=cookie,data={'config':no_age,'expected_version':updated_form['version']},status=400)
    upload('/api/inquiries',candidate_fields,[],status=400)
    custom_application=upload('/api/inquiries',{**candidate_fields,'age':'18','guardian_consent':'','custom_experience':'Проверочный опыт из редактора'},[])
    custom_record=next(i for i in api('/api/studio/data',cookie=cookie)['inquiries'] if i['id']==custom_application['id'])
    check('custom answers retain labels and adults do not need the minor checkbox',custom_record['custom_data']['fields']==[{'key':'custom_experience','label':'Опыт работы','type':'textarea','value':'Проверочный опыт из редактора'}] and custom_record['guardian_consent'] is None)
    custom_mail=['\n'.join(part.get_content() for part in message.walk() if part.get_content_type()=='text/plain') for message in mail_messages()]
    check('custom questionnaire answers are included in full emails',any('Опыт работы: Проверочный опыт из редактора' in text for text in custom_mail))
    api('/api/studio/inquiries/'+custom_application['id'],method='DELETE',cookie=cookie)
    api('/api/studio/forms/application',method='PUT',cookie=cookie,data={'config':original_forms['application'],'expected_version':updated_form['version']})
    booking_config=json.loads(json.dumps(original_forms['booking']))
    booking_config['fields']+= [{'key':'custom_format','label':'Формат работы','type':'select','visible':True,'required':True,'full':False,'placeholder':'','help':'','options':[['Каталог','Каталог'],['Показ','Показ']]},{'key':'custom_confirm','label':'Подтверждаю детали проекта','type':'checkbox','visible':True,'required':True,'full':True,'placeholder':'','help':'','options':[]}]
    updated_booking=api('/api/studio/forms/booking',method='PUT',cookie=cookie,data={'config':booking_config,'expected_version':original_forms['booking']['version']})
    upload('/api/inquiries',{**base,'kind':'booking','custom_format':'Неверно','custom_confirm':'yes'},[],status=400)
    upload('/api/inquiries',{**base,'kind':'booking','custom_format':'Показ'},[],status=400)
    custom_booking=upload('/api/inquiries',{**base,'kind':'booking','custom_format':'Показ','custom_confirm':'yes'},[])
    submitted_booking=next(i for i in api('/api/studio/data',cookie=cookie)['inquiries'] if i['id']==custom_booking['id'])
    check('booking editor enforces custom select choices and required checkboxes',[field['value'] for field in submitted_booking['custom_data']['fields']]==['Показ','Да'])
    api('/api/studio/inquiries/'+custom_booking['id'],method='DELETE',cookie=cookie)
    api('/api/studio/forms/booking',method='PUT',cookie=cookie,data={'config':original_forms['booking'],'expected_version':updated_booking['version']})
    layout=api('/api/studio/data',cookie=cookie)['layout']
    new_nav=[{'id':'test-phone','label':'Букинг: +7 000 000-00-00','type':'phone','value':'+7 000 000-00-00','source':'','enabled':True,'placement':'actions'},*layout['navigation']]
    layout=api('/api/studio/layout',method='PUT',cookie=cookie,data={'navigation':new_nav,'expected_version':layout['version']})
    footer_block={'id':'test-footer','title':'Адрес букинга','kind':'content','align':'right','width':2,'enabled':True,'items':[{'id':'test-address','label':'Офис','type':'address','value':'Тестовый адрес 42','source':'','enabled':True},{'id':'test-xss','label':'','type':'text','value':'<script>unsafe</script>','source':'','enabled':True}]}
    layout=api('/api/studio/layout',method='PUT',cookie=cookie,data={'footer':[footer_block,*layout['footer']],'expected_version':layout['version']})
    chrome=api('/api/public')['chrome']
    check('menu placement and footer block order, width and alignment persist',chrome['navigation'][0]['placement']=='actions' and 'tel:+70000000000' in chrome['navigation'][0]['html'] and 'align-right width-2' in chrome['footer'] and chrome['footer'].index('Адрес букинга')<chrome['footer'].index('Реквизиты'))
    check('footer editor escapes text and includes the address', '&lt;script&gt;unsafe&lt;/script&gt;' in chrome['footer'] and '<script>unsafe</script>' not in chrome['footer'] and 'Тестовый адрес 42' in chrome['footer'] and 'Брестская' in chrome['footer'])
    for path in ['/privacy','/consent','/cookies',admin_path]:
        _,page=expect(path);check('shared edited footer is rendered on '+path,'Тестовый адрес 42'.encode() in page)
    for unsafe in ['javascript:alert(1)','//evil.example','/\\evil.example']:
        expect('/api/studio/layout',method='PUT',cookie=cookie,data={'navigation':[{'id':'bad','label':'Bad','type':'link','value':unsafe,'source':'','enabled':True}],'expected_version':layout['version']},status=400)
    old_layout_version=layout['version']
    layout=api('/api/studio/layout',method='PUT',cookie=cookie,data={'navigation':layout['navigation'],'expected_version':layout['version']})
    expect('/api/studio/layout',method='PUT',cookie=cookie,data={'footer':layout['footer'],'expected_version':old_layout_version},status=409)
    locale_layout=api('/api/studio/data',cookie=cookie)['layout']
    main_item=next(item for item in locale_layout['navigation'] if item['id']=='nav-models')
    main_item['label']='Основной борд';main_item['label_en']='Main board'
    locale_layout=api('/api/studio/layout',method='PUT',cookie=cookie,data={'navigation':locale_layout['navigation'],'expected_version':locale_layout['version']})
    localization=api('/api/public')
    check('menu labels drive catalog titles in both languages',localization['page_titles']['ru']['main']=='Основной борд' and localization['page_titles']['en']['main']=='Main board' and any('Основной борд' in item['html'] for item in localization['chrome']['locales']['ru']['navigation']) and any('Main board' in item['html'] for item in localization['chrome']['locales']['en']['navigation']))
    edited_pages={'main':{'title':'Наш основной состав','title_en':'Our main board'},'about':{'title':'Об агентстве Grace','title_en':'About Grace'}}
    locale_layout=api('/api/studio/layout',method='PUT',cookie=cookie,data={'pages':edited_pages,'expected_version':locale_layout['version']})
    page_data=api('/api/public')['page_titles']
    check('page titles can be edited independently in RU and EN',page_data['ru']['main']=='Наш основной состав' and page_data['en']['main']=='Our main board' and page_data['ru']['about']=='Об агентстве Grace' and page_data['en']['about']=='About Grace')
    locale_layout=api('/api/studio/layout',method='PUT',cookie=cookie,data={'pages':{'main':{'title':'','title_en':''}},'expected_version':locale_layout['version']})
    check('clearing a separate page title restores the navigation name',api('/api/public')['page_titles']['ru']['main']=='Основной борд')
    expect('/api/studio/layout',method='PUT',cookie=cookie,data={'pages':{'unknown-page':{'title':'Bad'}},'expected_version':locale_layout['version']},status=400)
    locale_footer=locale_layout['footer'];translated_block=next(block for block in locale_footer if block['id']=='test-footer')
    translated_block['title_en']='Booking office'
    translated_block['items'][0]['label_en']='Office';translated_block['items'][0]['value_en']='42 Test Street'
    translated_block['items'][1]['value_en']='<img src=x onerror=alert(1)>'
    locale_layout=api('/api/studio/layout',method='PUT',cookie=cookie,data={'footer':locale_footer,'expected_version':locale_layout['version']})
    bilingual=api('/api/public')['chrome']['locales'];english=bilingual['en']['footer'];russian=bilingual['ru']['footer']
    check('footer renders manually entered EN text, headers and standard links','Booking office' in english and 'Office: ' in english.replace('</span>','') and '42 Test Street' in english and 'Personal data processing consent' in english and 'Privacy policy' in english and 'Cookie preferences' in english and '/privacy?lang=en' in english and 'Адрес букинга' in russian and 'Тестовый адрес 42' in russian)
    check('English footer values are escaped and contacts keep their types','&lt;img src=x onerror=alert(1)&gt;' in english and '<img src=x onerror=alert(1)>' not in english and 'mailto:info@grace-models.ru' in english)
    for route in ['/consent?lang=en','/privacy?lang=en','/cookies?lang=en']:
        _,page=expect(route);check('English footer survives opening '+route,b'Booking office' in page and b'Cookie preferences' in page and b'Back to home' in page and b'{{HOME_' not in page)
    for unsafe in ['javascript:alert(1)','//evil.example']:
        expect('/api/studio/layout',method='PUT',cookie=cookie,data={'navigation':[{**main_item,'value_en':unsafe}],'expected_version':locale_layout['version']},status=400)
    without_english=[{key:value for key,value in item.items() if key not in ['label_en','value_en']} for item in locale_layout['navigation']]
    locale_layout=api('/api/studio/layout',method='PUT',cookie=cookie,data={'navigation':without_english,'expected_version':locale_layout['version']})
    check('older editor payloads preserve existing English labels',next(item for item in locale_layout['navigation'] if item['id']=='nav-models')['label_en']=='Main board')
    people=api('/api/studio/data',cookie=cookie)['contacts']
    check('the three supplied agency Telegram contacts are available',len(people['items'])==3 and people['items'][0]['telegram']=='https://t.me/Yulia_Grace_Models')
    hidden_person={'id':'hidden-scout','name':'Private Scout','role':'Скрытый контакт','telegram':'@HiddenScout','enabled':False}
    public_person={'id':'test-scout','name':'Тестовый сотрудник','role':'Кастинги и показы','telegram':'@TestScout','enabled':True}
    saved_people=api('/api/studio/contacts',method='PUT',cookie=cookie,data={'items':[public_person,hidden_person,*people['items']],'expected_version':people['version']})
    public_people=api('/api/public')['contacts']['items']
    check('multiple Telegram roles, order and hidden contacts persist privately',public_people[0]['role']=='Кастинги и показы' and public_people[0]['telegram']=='https://t.me/TestScout' and not any(person['id']=='hidden-scout' for person in public_people) and len(saved_people['items'])==5)
    expect('/api/studio/contacts',method='PUT',cookie=cookie,data={'items':people['items'],'expected_version':people['version']},status=409)
    expect('/api/studio/contacts',method='PUT',cookie=cookie,data={'items':[{**public_person,'telegram':'https://evil.example/TestScout'}],'expected_version':saved_people['version']},status=400)
    api('/api/studio/contacts',method='PUT',cookie=cookie,data={'items':people['items'],'expected_version':saved_people['version']})
    public_snapshot=json.dumps(api('/api/public'),ensure_ascii=False).lower()
    check('public pages use the new agency email without exposing mail routing','info@grace-models.ru' in public_snapshot and 'info@grace-models.com' not in public_snapshot and 'gracemodelsmail@gmail.com' not in public_snapshot)
    key=candidate['attachments'][0]['key'];private_path='/api/studio/files/'+key
    expect(private_path,status=401);expect('/media/'+key,status=404)
    headers,attachment=expect(private_path,cookie=cookie);check('candidate files stay private and downloadable',attachment==png and 'attachment;' in headers.get('Content-Disposition',''))
    api('/api/studio/inquiries/'+application['id'],method='PUT',data={'status':'review','internal_note':'Заметка только команды'},cookie=cookie)
    public_text=json.dumps(api('/api/public'),ensure_ascii=False);check('public API does not reveal contacts or notes',all(value not in public_text for value in ['fixture@example.test','Заметка только команды','@fixture_candidate','files.example.test/portfolio']))
    documents=api('/api/studio/data',cookie=cookie)['documents'];old_consent=documents['consent']
    revised_body=old_consent['body']+'\n\n## Дополнение\n\nПроверочная редакция согласия.'
    revision=api('/api/studio/documents/consent',method='PUT',cookie=cookie,data={'title':old_consent['title'],'body':revised_body,'expected_version':old_consent['version']})
    _,latest_document=expect('/consent');_,old_document=expect('/consent?version='+old_consent['version'])
    check('consent can be edited while keeping the prior published text','Проверочная редакция согласия.'.encode() in latest_document and 'Проверочная редакция согласия.'.encode() not in old_document)
    expect('/api/studio/documents/consent',method='PUT',cookie=cookie,data={'title':old_consent['title'],'body':'stale','expected_version':old_consent['version']},status=409)
    upload('/api/inquiries',{**base,'kind':'booking'},[],status=409)
    previous_booking=next(i for i in api('/api/studio/data',cookie=cookie)['inquiries'] if i['id']==booking['id'])
    check('new consent is required without changing historic confirmations',api('/api/public')['documents']['consent']['version']==revision['version'] and previous_booking['consent_version']==old_consent['version'] and previous_booking['consent_document_url']=='/consent?version='+old_consent['version'])
    check('a stale form can fetch the current document revisions',api('/api/documents')==api('/api/public')['documents'])
    base['consent_version']=revision['version']
    old_policy=documents['privacy']
    api('/api/studio/documents/privacy',method='PUT',cookie=cookie,data={'title':'Проверка политики','body':'## Новый раздел\n\n<script>alert(1)</script>\n\n**Описание** и ссылка https://grace-models.ru/','expected_version':old_policy['version']})
    _,policy=expect('/privacy');check('privacy editor publishes safe formatted text',b'<h2>' in policy and b'&lt;script&gt;' in policy and b'<script>alert(1)</script>' not in policy)
    check('privacy changes do not overwrite the consent revision',api('/api/public')['documents']['consent']['version']==revision['version'])
    def parallel_booking(number):return upload('/api/inquiries',{**base,'kind':'booking','company':'Concurrent '+str(number)},[])
    with ThreadPoolExecutor(max_workers=4) as pool:parallel=list(pool.map(parallel_booking,range(4)))
    check('concurrent submissions are not lost',len(api('/api/studio/data',cookie=cookie)['inquiries'])==6)
    check('new submissions record the published consent revision',all(next(i for i in api('/api/studio/data',cookie=cookie)['inquiries'] if i['id']==item['id'])['consent_version']==revision['version'] for item in parallel))
    if args.backup:
        from backup_fixture import check_full_backup
        check_full_backup(globals())
    api('/api/studio/inquiries/'+application['id'],method='DELETE',cookie=cookie)
    check('deleting inquiries also removes private files',not (temporary/'private-data/uploads'/key).exists())
    story={'title':'PHP новость','summary':'Кратко','body':'Текст','published':False,'published_at':'2026-11-14','image':photo['url']}
    api('/api/studio/news',method='POST',data=story,cookie=cookie);private_story=next(n for n in api('/api/studio/data',cookie=cookie)['news'] if n['title']=='PHP новость')
    check('news drafts are private',not any(n['title']=='PHP новость' for n in api('/api/public')['news']))
    story['published']=True;api('/api/studio/news/'+private_story['id'],method='PUT',data=story,cookie=cookie)
    check('news publication works',any(n['title']=='PHP новость' for n in api('/api/public')['news']))
    api('/api/studio/settings',method='PUT',data={'news_enabled':False},cookie=cookie)
    hidden=api('/api/public');check('news visibility toggle saves a boolean without deleting articles',hidden['settings']['news_enabled'] is False and any(n['title']=='PHP новость' for n in hidden['news']))
    api('/api/studio/settings',method='PUT',data={'news_enabled':True},cookie=cookie)
    check('news block can be restored',api('/api/public')['settings']['news_enabled'] is True)
    api('/api/studio/news/'+private_story['id'],method='DELETE',cookie=cookie)
    api('/api/studio/settings',method='PUT',data={'name':'Grace Models','city':'Проверенный город','telegram':'javascript:alert(1)'},cookie=cookie)
    settings=api('/api/public')['settings'];check('settings persist and unsafe links are removed',settings['city']=='Проверенный город' and settings['telegram']=='')
    expect('/api/studio/settings',method='PUT',data={'name':'Wrong'},cookie=cookie,headers={'Origin':'https://other.example'},status=403)
    headers,body=expect('/api/studio/export',cookie=cookie);backup=json.loads(body);check('backup export excludes credentials','admin_hash' not in body.decode() and 'token_hash' not in body.decode() and 'fixture-smtp-password-not-for-export' not in body.decode() and backup['settings']['name']=='Grace Models')
    check('backup includes all consent text revisions',len(backup['documents']['consent']['history'])==len(documents['consent']['history'])+1 and all('body' in version for version in backup['documents']['consent']['history']))
    public_text=json.dumps(api('/api/public'));check('public data excludes mail routing and SMTP secrets','gracemodelsmail@gmail.com' not in public_text and 'fixture-smtp-password-not-for-export' not in public_text)
    stop();start()
    check('session and data survive server restart',api('/api/studio/data',cookie=cookie)['settings']['city']=='Проверенный город')
    other_headers,_=expect('/api/studio/login',method='POST',data={'login':admin,'password':password});other=other_headers['Set-Cookie'].split(';')[0]
    expect('/api/studio/logout',method='POST',cookie=cookie,data={});expect('/api/studio/data',cookie=cookie,status=401)
    check('logging out one device preserves another device',api('/api/studio/data',cookie=other)['user']['login']==admin)
    for m in api('/api/studio/data',cookie=other)['models']:api('/api/studio/models/'+m['id'],method='DELETE',cookie=other)
    check('deleted demo models never reappear',api('/api/public')['models']==[])
    for _ in range(6):expect('/api/studio/login',method='POST',data={'login':admin,'password':'wrong'},status=401)
    expect('/api/studio/login',method='POST',data={'login':admin,'password':password},status=429)
    check('password brute force is rate-limited',True)
    print(json.dumps({'backend':args.driver,'checks':len(checks),'passed':True,'php':args.php,'artifacts_directory':str(temporary)}),flush=True)
except Exception:
    if (runtime/'error.log').exists():print((runtime/'error.log').read_text()[-6000:],flush=True)
    raise
finally:
    stop();smtp_fixture.shutdown();smtp_fixture.server_close()
