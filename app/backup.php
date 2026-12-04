<?php
declare(strict_types=1);
if (!defined('GRACE_ROOT')) { http_response_code(404); exit; }

const GRACE_BACKUP_LEASE = 120;
function grace_backup_base(): string { return grace_config()['data_dir'].'/.grace-backups'; }
function grace_backup_lease_file(): string { return grace_config()['data_dir'].'/.grace-backup-lease.php'; }
function grace_backup_paused(): bool {
    $file=grace_backup_lease_file();if (!is_file($file)) return false;
    try { $lease=grace_transfer_load($file);return (int)($lease['expires'] ?? 0)>time(); }
    catch (Throwable) { return (int)filemtime($file)+GRACE_BACKUP_LEASE>time(); }
}
function grace_backup_shared_gate() {
    $stream=fopen(grace_config()['data_dir'].'/.grace-backup-gate','c');
    if (!$stream || !flock($stream,LOCK_SH)) throw new RuntimeException('Не удалось проверить доступ к данным сайта.');
    if (grace_backup_paused()) { flock($stream,LOCK_UN);fclose($stream);return null; }
    return $stream;
}
function grace_backup_write_guard(string $path,string $method): void {
    if (in_array($method,['GET','HEAD','OPTIONS'],true) || str_starts_with($path,'/api/studio/backups')) return;
    $gate=grace_backup_shared_gate();
    if (!$gate) { header('Retry-After: 30');grace_error('Сейчас создаётся резервная копия. Сайт доступен для просмотра; отправьте заявку или сохраните изменения немного позже.',503); }
    $GLOBALS['grace_backup_write_gate']=$gate;
}
function grace_backup_directory(string $id): string {
    if (!preg_match('/^[a-f0-9]{32}$/',$id)) grace_error('Резервная копия не найдена.',404);
    return grace_backup_base().'/'.$id;
}
function grace_backup_public(array $job): array {
    $names=['waiting'=>'Завершаем текущие изменения','database'=>'Сохраняем базу данных','archive'=>'Копируем файлы сайта и фотографии','central'=>'Завершаем ZIP-архив','ready'=>'Архив готов','cancelled'=>'Создание отменено','failed'=>'Копия не создана'];
    return ['id'=>$job['id'],'status'=>$job['status'],'label'=>$names[$job['status']] ?? 'Подготовка','created_at'=>$job['created_at'],'files_done'=>$job['file_index'] ?? 0,'files_total'=>count($job['files'] ?? []),'bytes_done'=>$job['bytes_done'] ?? 0,'bytes_total'=>$job['bytes_total'] ?? 0,'error'=>$job['error'] ?? '', 'expires_at'=>$job['expires_at'] ?? 0,'size'=>$job['archive_size'] ?? 0,'filename'=>$job['filename'],'download_url'=>$job['status']==='ready'?'/api/studio/backups/'.$job['id'].'/download':null];
}
function grace_backup_unlock(array $job): void {
    $file=grace_backup_lease_file();
    if (is_file($file)) { try { $lease=grace_transfer_load($file);if (($lease['id'] ?? '')===$job['id']) @unlink($file); }catch (Throwable) {} }
}
function grace_backup_heartbeat(array $job): void { grace_transfer_save(grace_backup_lease_file(),['id'=>$job['id'],'expires'=>time()+GRACE_BACKUP_LEASE]); }
function grace_backup_start(): array {
    if (PHP_INT_SIZE<8) grace_error('Для полного бэкапа требуется 64-разрядный PHP 8.1 или новее.',503);
    $base=grace_backup_base();if (!is_dir($base) && !mkdir($base,0700,true)) grace_error('Папка данных недоступна для резервного копирования.',503);
    $mutex=fopen($base.'/create.lock','c');flock($mutex,LOCK_EX);
    try {
        foreach (new DirectoryIterator($base) as $entry) {
            if (!$entry->isDir() || !preg_match('/^[a-f0-9]{32}$/',$entry->getFilename())) continue;
            $file=$entry->getPathname().'/job.php';if (!is_file($file)) continue;$old=grace_transfer_load($file);
            if (!in_array($old['status'],['ready','failed','cancelled'],true) && grace_backup_paused()) {
                $lease=grace_transfer_load(grace_backup_lease_file());if (($lease['id'] ?? '')===$old['id']) return grace_backup_public($old);
            }
            if (($old['expires_at'] ?? 0)<time()) grace_transfer_remove($entry->getPathname());
        }
        $id=bin2hex(random_bytes(16));$directory=$base.'/'.$id;mkdir($directory,0700);mkdir($directory.'/parts',0700);
        $stamp=(new DateTimeImmutable('now',new DateTimeZone('Europe/Moscow')))->format('Y-m-d-His');
        $job=['id'=>$id,'status'=>'waiting','created_at'=>grace_now(),'expires_at'=>time()+86400,'filename'=>'grace-models-full-backup-'.$stamp.'.zip','files'=>[],'file_index'=>0,'bytes_done'=>0,'bytes_total'=>0,'zip_offset'=>0,'index_bytes'=>0,'table_index'=>0,'row_offset'=>0,'parts'=>[],'data_files'=>[]];
        grace_audit('Начато полное резервное копирование',substr($id,0,8));
        grace_transfer_save($directory.'/job.php',$job);grace_backup_heartbeat($job);
        return grace_backup_public($job);
    } finally { flock($mutex,LOCK_UN);fclose($mutex); }
}
function grace_backup_scan(string $root,bool $private,array &$job): void {
    $root=rtrim($root,'/');
    $filter=new RecursiveCallbackFilterIterator(new RecursiveDirectoryIterator($root,FilesystemIterator::SKIP_DOTS),static function($file) use ($private): bool {
        $name=$file->getFilename();
        if ($private && ($name==='.grace-backups' || str_starts_with($name,'.grace-backup-') || str_starts_with($name,'.grace-restore-') || preg_match('/^grace-models\.sqlite(?:-wal|-shm|-journal)?$/',$name))) return false;
        if (!$private && in_array($name,['.git','node_modules','.openai','grace-backup','grace-restore-key.php','grace-restore-state.php','BACKUP_README.txt'],true)) return false;
        if ($file->isLink()) throw new RuntimeException('Найдена символическая ссылка «'.$name.'». Для полной копии сначала замените её обычным файлом или обратитесь в поддержку хостинга.');
        return true;
    });
    foreach (new RecursiveIteratorIterator($filter) as $file) {
        if (!$file->isFile()) continue;
        if (!$file->isReadable()) throw new RuntimeException('Не удалось прочитать файл «'.$file->getFilename().'».');
        $relative=grace_transfer_path(substr($file->getPathname(),strlen($root)+1));
        $payload=$private?'grace-backup/files/'.count($job['data_files']).'.php':($relative==='config.php'?'grace-backup/original-config.php':$relative);
        $prefix=($private || $relative==='config.php')?GRACE_TRANSFER_STUB:'';
        $record=['source'=>$file->getPathname(),'name'=>$payload,'size'=>$file->getSize()+strlen($prefix),'source_size'=>$file->getSize(),'mtime'=>$file->getMTime(),'prefix'=>$prefix,'mode'=>($private || $relative==='config.php')?0600:($file->getPerms()&0777)];
        if ($private) { $record['data_index']=count($job['data_files']);$job['data_files'][]=['path'=>$relative,'payload'=>$payload,'size'=>$file->getSize(),'sha256'=>'']; }
        $job['files'][]=$record;$job['bytes_total']+=$record['size'];
        if (count($job['files'])>25000) throw new RuntimeException('В папке более 25 000 файлов. Для такого объёма используйте резервирование средствами хостинга.');
    }
}
function grace_backup_prepare(array &$job,string $directory): bool {
    $gate=fopen(grace_config()['data_dir'].'/.grace-backup-gate','c');
    if (!flock($gate,LOCK_EX|LOCK_NB)) { fclose($gate);return false; }
    try {
        if (!is_file(GRACE_ROOT.'/grace-restore.php')) throw new RuntimeException('Обновление загружено не полностью. Загрузите grace-restore.php в папку сайта и создайте копию заново.');
        $pdo=grace_db();$mysql=grace_config()['database']['driver']==='mysql';$prefix=grace_config()['database']['prefix'];$tables=[];
        if ($mysql) {
            foreach ($pdo->query('SHOW FULL TABLES')->fetchAll(PDO::FETCH_NUM) as $row) if (str_starts_with($row[0],$prefix)) {
                if ($row[1]!=='BASE TABLE') throw new RuntimeException('В базе есть представления. Используйте экспорт базы средствами хостинга.');
                $tables[]=$row[0];
            }
        } else foreach ($pdo->query("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")->fetchAll(PDO::FETCH_COLUMN) as $name) if (str_starts_with($name,$prefix)) $tables[]=$name;
        sort($tables);$job['tables']=[];
        foreach ($tables as $name) {
            $quoted=grace_transfer_identifier($name);
            $columns=$pdo->query($mysql?'SHOW COLUMNS FROM '.$quoted:'PRAGMA table_info('.$quoted.')')->fetchAll();
            $primary=[];foreach ($columns as $column) if ($mysql?$column['Key']==='PRI':(int)$column['pk']>0) $primary[]=$column[$mysql?'Field':'name'];
            if (!$primary) throw new RuntimeException('У таблицы «'.$name.'» нет первичного ключа. Используйте экспорт средствами хостинга.');
            $sql=$mysql?$pdo->query('SHOW CREATE TABLE '.$quoted)->fetch(PDO::FETCH_NUM)[1]:$pdo->query("SELECT sql FROM sqlite_master WHERE type='table' AND name=".$pdo->quote($name))->fetchColumn();
            $job['tables'][]=['name'=>$name,'sql'=>$sql,'primary'=>$primary,'order'=>($mysql || stripos($sql,'WITHOUT ROWID')!==false)?$primary:['rowid'],'columns'=>array_column($columns,$mysql?'Field':'name'),'rows'=>(int)$pdo->query('SELECT COUNT(*) FROM '.$quoted)->fetchColumn()];
        }
        if (!$job['tables']) throw new RuntimeException('Не найдены таблицы сайта.');
        grace_backup_scan(GRACE_ROOT,false,$job);grace_backup_scan(grace_config()['data_dir'],true,$job);
        $free=disk_free_space($directory);if ($free!==false && $free<$job['bytes_total']+64*1024*1024) throw new RuntimeException('Для копии недостаточно свободного места на хостинге. Освободите место или скачайте резервную копию через NIC.ru.');
        $stub="<?php\nhttp_response_code(503);\nreturn ['installed'=>false,'data_dir'=>''];\n";
        $key="<?php\nif (!defined('GRACE_RESTORE_AUTH')) { http_response_code(404); exit; }\nreturn '".bin2hex(random_bytes(24))."';\n";
        foreach (['config.php'=>$stub,'grace-restore-key.php'=>$key,'BACKUP_README.txt'=>grace_backup_readme()] as $name=>$content) {
            $path=$directory.'/parts/'.str_replace('.','-',$name);grace_transfer_write($path,$content);
            $job['files'][]=['source'=>$path,'name'=>$name,'size'=>strlen($content),'source_size'=>strlen($content),'mtime'=>time(),'prefix'=>'','mode'=>$name==='BACKUP_README.txt'?0644:0600];$job['bytes_total']+=strlen($content);
        }
        $job['config']=grace_config();$job['status']='database';
        return true;
    } finally { flock($gate,LOCK_UN);fclose($gate); }
}
function grace_backup_readme(): string {
    return "Grace Models — полная резервная копия\n\n1. Загрузите ZIP в закрытую папку вне папки сайта. Распакуйте его содержимое в пустую папку сайта НА НОВОМ аккаунте хостинга. Не оставляйте ZIP в публичной папке.\n2. Откройте https://ВАШ-ДОМЕН/grace-restore.php.\n3. В файловом менеджере откройте grace-restore-key.php и скопируйте код между кавычками после return.\n4. Введите код на странице восстановления, затем новые имя базы, пользователя, пароль и папку данных вне папки сайта.\n5. Восстановление перенесёт настройки, записи и фотографии и сохранит вход администратора.\n6. До переключения домена проверьте копию. Почта на проверочной копии приостановлена. После остановки старого сайта войдите в админку → Резервная копия → Включить отправку почты.\n\nНе распаковывайте архив поверх действующего сайта. config.php в архиве временно отключает сайт до ввода новых реквизитов; исходная конфигурация сохранена внутри защищённой копии. Папка grace-backup и код восстановления удаляются после переноса.\n\nАрхив содержит персональные данные, рабочие реквизиты базы и SMTP. Храните его на компьютере или в закрытом хранилище.\n\nDNS, сертификаты, почтовые ящики с письмами и задания планировщика NIC.ru переносятся отдельно через панель хостинга.\n";
}
function grace_backup_database_step(array &$job,string $directory): void {
    if ($job['table_index']>=count($job['tables'])) { $job['status']='archive';return; }
    $table=$job['tables'][$job['table_index']];$quoted=grace_transfer_identifier($table['name']);
    $rows=grace_rows('SELECT * FROM '.$quoted.' ORDER BY '.implode(',',array_map('grace_transfer_identifier',$table['order'])).' LIMIT 100 OFFSET '.(int)$job['row_offset']);
    if (!$rows) {
        if ($job['row_offset']!==$table['rows']) throw new RuntimeException('База изменилась во время копирования. Создайте копию заново.');
        $job['table_index']++;$job['row_offset']=0;return;
    }
    $name='db-'.count($job['parts']).'.php';$path=$directory.'/parts/'.$name;
    grace_transfer_save($path,['table'=>$table['name'],'rows'=>$rows]);$size=filesize($path);
    $job['parts'][]=['payload'=>'grace-backup/database/'.$name,'sha256'=>hash_file('sha256',$path),'table'=>$table['name'],'rows'=>count($rows)];
    $job['files'][]=['source'=>$path,'name'=>'grace-backup/database/'.$name,'size'=>$size,'source_size'=>$size,'mtime'=>filemtime($path),'prefix'=>'','mode'=>0600];
    $job['bytes_total']+=$size;$job['row_offset']+=count($rows);
}
function grace_backup_archive_step(array &$job,string $directory): void {
    $zip=fopen($directory.'/archive.zip','c+b');$index=fopen($directory.'/central.jsonl','c+b');
    try {
        ftruncate($zip,$job['zip_offset']);fseek($zip,$job['zip_offset']);ftruncate($index,$job['index_bytes']);fseek($index,$job['index_bytes']);
        if (!isset($job['files'][$job['file_index']])) {
            if (empty($job['manifest_added'])) {
                $path=$directory.'/parts/manifest.php';
                grace_transfer_save($path,['format'=>GRACE_TRANSFER_FORMAT,'version'=>GRACE_VERSION,'created_at'=>$job['created_at'],'config'=>$job['config'],'tables'=>$job['tables'],'parts'=>$job['parts'],'files'=>$job['data_files']]);
                $size=filesize($path);$job['files'][]=['source'=>$path,'name'=>'grace-backup/manifest.php','size'=>$size,'source_size'=>$size,'mtime'=>filemtime($path),'prefix'=>'','mode'=>0600];$job['bytes_total']+=$size;$job['manifest_added']=true;
            } else { $job['status']='central';$job['central_offset']=$job['zip_offset'];$job['central_read']=0;return; }
        }
        $file=$job['files'][$job['file_index']];
        if (is_link($file['source']) || !is_file($file['source']) || filesize($file['source'])!==$file['source_size'] || filemtime($file['source'])!==$file['mtime']) throw new RuntimeException('Файл изменился или исчез во время копирования. Создайте копию заново.');
        $entry=$job['current'] ?? grace_transfer_zip_begin($zip,$file);
        if ($entry['written']===0 && $file['prefix']!=='') { grace_transfer_zip_data($zip,$entry,$file['prefix']);$job['bytes_done']+=strlen($file['prefix']); }
        $source=fopen($file['source'],'rb');
        try {
            fseek($source,$entry['written']-strlen($file['prefix']));$remaining=$entry['size']-$entry['written'];
            if ($remaining>0) { $bytes=fread($source,min(2*1024*1024,$remaining));if ($bytes==='') throw new RuntimeException('Не удалось дочитать файл.');grace_transfer_zip_data($zip,$entry,$bytes);$job['bytes_done']+=strlen($bytes); }
        } finally { fclose($source); }
        if ($entry['written']===$entry['size']) {
            $entry=grace_transfer_zip_end($zip,$entry);fwrite($index,json_encode(array_intersect_key($entry,array_flip(['name','size','mtime','offset','time','date','crc','large','mode'])),JSON_THROW_ON_ERROR)."\n");
            if (isset($file['data_index'])) $job['data_files'][$file['data_index']]['sha256']=hash_file('sha256',$file['source']);
            $job['file_index']++;unset($job['current']);
        } else $job['current']=$entry;
        fflush($zip);fflush($index);$job['zip_offset']=ftell($zip);$job['index_bytes']=ftell($index);
    } finally { fclose($zip);fclose($index); }
}
function grace_backup_central_step(array &$job,string $directory): void {
    $zip=fopen($directory.'/archive.zip','c+b');$index=fopen($directory.'/central.jsonl','rb');
    try {
        ftruncate($zip,$job['zip_offset']);fseek($zip,$job['zip_offset']);fseek($index,$job['central_read']);
        for ($i=0;$i<100;$i++) { $line=fgets($index);if ($line===false) break;grace_transfer_zip_central($zip,json_decode($line,true,32,JSON_THROW_ON_ERROR)); }
        $job['central_read']=ftell($index);
        if (feof($index)) {
            $lease=grace_transfer_load(grace_backup_lease_file());if (($lease['id'] ?? '')!==$job['id'] || (int)$lease['expires']<=time()) throw new RuntimeException('Истекло время согласованного копирования. Создайте копию заново.');
            grace_transfer_zip_finish($zip,$job['file_index'],$job['central_offset']);$job['status']='ready';$job['archive_size']=ftell($zip);$job['expires_at']=time()+86400;grace_backup_unlock($job);
        }
        fflush($zip);$job['zip_offset']=ftell($zip);
    } finally { fclose($zip);fclose($index); }
}
function grace_backup_work(string $id,bool $cancel=false): array {
    $directory=grace_backup_directory($id);if (!is_file($directory.'/job.php')) grace_error('Резервная копия не найдена.',404);
    $mutex=fopen($directory.'/work.lock','c');if (!flock($mutex,LOCK_EX|LOCK_NB)) { fclose($mutex);return grace_backup_public(grace_transfer_load($directory.'/job.php')); }
    try {
        $job=grace_transfer_load($directory.'/job.php');
        if ($cancel) {
            $job['status']='cancelled';grace_backup_unlock($job);@unlink($directory.'/archive.zip');@unlink($directory.'/central.jsonl');
            if (is_dir($directory.'/parts')) grace_transfer_remove($directory.'/parts');
            unset($job['config'],$job['tables'],$job['parts'],$job['data_files'],$job['current']);$job['files']=[];
        }
        elseif (!in_array($job['status'],['ready','failed','cancelled'],true)) {
            try {
                $lease=grace_transfer_load(grace_backup_lease_file());
                if (($lease['id'] ?? '')!==$id || (int)$lease['expires']<=time()) throw new RuntimeException('Создание было прервано: страница долго не отвечала. Начните новый бэкап, чтобы сохранить согласованную копию.');
                grace_backup_heartbeat($job);$deadline=microtime(true)+1.2;$budget=0;
                do {
                    if ($job['status']==='waiting' && !grace_backup_prepare($job,$directory)) break;
                    elseif ($job['status']==='database') grace_backup_database_step($job,$directory);
                    elseif ($job['status']==='archive') { grace_backup_archive_step($job,$directory);$budget+=2*1024*1024; }
                    elseif ($job['status']==='central') grace_backup_central_step($job,$directory);
                    grace_transfer_save($directory.'/job.php',$job);
                } while (microtime(true)<$deadline && $budget<8*1024*1024 && !in_array($job['status'],['ready','failed','cancelled'],true));
            } catch (Throwable $error) { $job['status']='failed';$job['error']=$error instanceof PDOException?'Не удалось сохранить базу данных. Проверьте подключение и свободное место.':$error->getMessage();grace_backup_unlock($job);@unlink($directory.'/archive.zip'); }
        }
        grace_transfer_save($directory.'/job.php',$job);return grace_backup_public($job);
    } finally { flock($mutex,LOCK_UN);fclose($mutex); }
}
function grace_backup_list(): array {
    $jobs=[];$base=grace_backup_base();if (!is_dir($base)) return [];
    foreach (new DirectoryIterator($base) as $entry) if ($entry->isDir() && preg_match('/^[a-f0-9]{32}$/',$entry->getFilename()) && is_file($entry->getPathname().'/job.php')) {
        $job=grace_transfer_load($entry->getPathname().'/job.php');if ($job['expires_at']>time()) $jobs[]=grace_backup_public($job);
    }
    usort($jobs,fn($a,$b)=>strcmp($b['created_at'],$a['created_at']));return $jobs;
}
function grace_backup_download(string $id): never {
    $directory=grace_backup_directory($id);if (!is_file($directory.'/job.php')) grace_error('Резервная копия не найдена.',404);$job=grace_transfer_load($directory.'/job.php');
    if ($job['status']!=='ready' || $job['expires_at']<=time()) grace_error('Архив ещё не готов или срок хранения истёк.',409);
    $path=$directory.'/archive.zip';$size=filesize($path);$start=0;$end=$size-1;
    if (isset($_SERVER['HTTP_RANGE'])) {
        if (!preg_match('/^bytes=(\d*)-(\d*)$/',$_SERVER['HTTP_RANGE'],$match) || ($match[1]==='' && $match[2]==='')) { header('Content-Range: bytes */'.$size);grace_error('Некорректный диапазон скачивания.',416); }
        if ($match[1]==='') $start=max(0,$size-(int)$match[2]);else { $start=(int)$match[1];if ($match[2]!=='') $end=min($end,(int)$match[2]); }
        if ($start>$end || $start>=$size) { header('Content-Range: bytes */'.$size);grace_error('Диапазон вне архива.',416); }
        http_response_code(206);header('Content-Range: bytes '.$start.'-'.$end.'/'.$size);
    }
    grace_headers();header('Cache-Control: private, no-store');header('X-Robots-Tag: noindex, nofollow');header('Accept-Ranges: bytes');header('Content-Type: application/zip');header('Content-Disposition: attachment; filename="'.$job['filename'].'"');header('Content-Length: '.($end-$start+1));
    $stream=fopen($path,'rb');fseek($stream,$start);$remaining=$end-$start+1;
    while ($remaining>0 && !connection_aborted()) { $bytes=fread($stream,min(1024*1024,$remaining));if ($bytes==='') break;echo $bytes;$remaining-=strlen($bytes); }
    fclose($stream);exit;
}
