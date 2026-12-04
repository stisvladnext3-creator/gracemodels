<?php
declare(strict_types=1);
if (!defined('GRACE_ROOT')) define('GRACE_ROOT',__DIR__);
require_once GRACE_ROOT.'/app/transfer.php';

function grace_restore_json(array $value,int $status=200): never {
    http_response_code($status);header('Content-Type: application/json; charset=utf-8');header('Cache-Control: no-store');header('X-Content-Type-Options: nosniff');echo json_encode($value,JSON_UNESCAPED_UNICODE|JSON_THROW_ON_ERROR);exit;
}
function grace_restore_manifest(): array {
    $manifest=grace_transfer_load(GRACE_ROOT.'/grace-backup/manifest.php');
    if (($manifest['format'] ?? 0)!==GRACE_TRANSFER_FORMAT || !in_array($manifest['config']['database']['driver'] ?? '',['mysql','sqlite'],true)) throw new RuntimeException('Формат резервной копии не поддерживается.');
    return $manifest;
}
function grace_restore_payload(string $relative): string {
    grace_transfer_path($relative);
    if (!str_starts_with($relative,'grace-backup/')) throw new RuntimeException('Некорректный файл восстановления.');
    $root=realpath(GRACE_ROOT.'/grace-backup');$path=realpath(GRACE_ROOT.'/'.$relative);
    if (!$root || !$path || !str_starts_with($path,$root.'/') || !is_file($path) || is_link(GRACE_ROOT.'/'.$relative)) throw new RuntimeException('Не найден файл из резервной копии. Распакуйте архив полностью.');
    return $path;
}
function grace_restore_pdo(array $state): PDO {
    $db=$state['database'];
    $dsn=$db['driver']==='mysql'?'mysql:host='.$db['host'].';port='.$db['port'].';dbname='.$db['name'].';charset=utf8mb4':'sqlite:'.$state['directory'].'/data/grace-models.sqlite';
    return new PDO($dsn,$db['user'] ?? null,$db['password'] ?? null,[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_DEFAULT_FETCH_MODE=>PDO::FETCH_ASSOC,PDO::ATTR_EMULATE_PREPARES=>false]);
}
function grace_restore_exists(PDO $pdo,string $name,bool $mysql): bool {
    $query=$pdo->prepare($mysql?'SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name=?':"SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?");$query->execute([$name]);return (int)$query->fetchColumn()>0;
}
function grace_restore_public(array $state): array {
    $labels=['schema'=>'Подготавливаем таблицы','database'=>'Восстанавливаем записи','files'=>'Восстанавливаем фотографии и файлы','verify'=>'Проверяем количество записей','publish'=>'Подключаем восстановленный сайт','complete'=>'Восстановление завершено'];
    return ['status'=>$state['status'],'label'=>$labels[$state['status']] ?? 'Подготовка','files_done'=>$state['file_index'],'files_total'=>$state['files_total'],'parts_done'=>$state['part_index'],'parts_total'=>$state['parts_total'],'admin_path'=>$state['status']==='complete'?$state['admin_path']:null,'mail_paused'=>true];
}
function grace_restore_start(array $input,array $manifest): array {
    $pointer=GRACE_ROOT.'/grace-restore-state.php';
    if (is_file($pointer)) { $saved=grace_transfer_load($pointer);return grace_transfer_load($saved['directory'].'/state.php'); }
    $path=trim((string)($input['data_dir'] ?? ''));
    if (!str_starts_with($path,'/') || str_contains($path,"\0") || str_contains($path,'\\')) throw new RuntimeException('Укажите полный путь к папке данных вне папки сайта.');
    if (!is_dir($path) && !@mkdir($path,0700,true)) throw new RuntimeException('PHP не может создать папку данных. Проверьте путь, open_basedir и права.');
    $path=realpath($path);$root=realpath(GRACE_ROOT);
    if (!$path || !$root || $path===$root || str_starts_with($path,$root.'/') || str_starts_with($root,$path.'/') || !is_writable($path)) throw new RuntimeException('Папка данных должна быть отдельной пустой папкой вне папки сайта, доступной PHP для записи.');
    if (iterator_count(new FilesystemIterator($path,FilesystemIterator::SKIP_DOTS))!==0) throw new RuntimeException('Папка данных уже содержит файлы. Укажите новую пустую папку.');
    $url=rtrim(trim((string)($input['site_url'] ?? '')),'/');$parts=parse_url($url);
    if (!$parts || !in_array($parts['scheme'] ?? '',['http','https'],true) || empty($parts['host']) || isset($parts['user']) || isset($parts['pass']) || isset($parts['query']) || isset($parts['fragment']) || !in_array($parts['path'] ?? '',['','/'],true)) throw new RuntimeException('Укажите адрес корня сайта: https://ваш-домен.ru');
    $source=$manifest['config']['database'];$db=['driver'=>$source['driver'],'prefix'=>$source['prefix']];
    if ($db['driver']==='mysql') {
        foreach (['host','name','user','password'] as $field) $db[$field]=(string)($input['db_'.$field] ?? '');
        $db['host']=trim($db['host']);$db['name']=trim($db['name']);$db['user']=trim($db['user']);$db['port']=filter_var($input['db_port'] ?? 3306,FILTER_VALIDATE_INT);
        if ($db['host']==='' || $db['name']==='' || $db['user']==='' || preg_match('/[;\x00-\x1f]/',$db['host'].$db['name']) || !$db['port'] || $db['port']<1 || $db['port']>65535) throw new RuntimeException('Проверьте сервер, порт, имя базы и имя пользователя нового аккаунта.');
    }
    $id=bin2hex(random_bytes(12));$directory=dirname($path).'/.grace-restore-'.$id;
    if (!mkdir($directory,0700) || !mkdir($directory.'/data',0700)) throw new RuntimeException('Не удалось создать временную папку восстановления.');
    $state=['id'=>$id,'directory'=>$directory,'data_dir'=>$path,'database'=>$db,'site_url'=>$url,'status'=>'schema','table_index'=>0,'part_index'=>0,'file_index'=>0,'file_offset'=>0,'verify_index'=>0,'parts_total'=>count($manifest['parts']),'files_total'=>count($manifest['files']),'admin_path'=>$manifest['config']['admin_path'],'map'=>[],'marker'=>'gr_restore_'.$id];
    try {
        $pdo=grace_restore_pdo($state);$mysql=$db['driver']==='mysql';
        foreach ($manifest['tables'] as $index=>$table) {
            grace_transfer_identifier($table['name']);
            if ($mysql && grace_restore_exists($pdo,$table['name'],true)) throw new RuntimeException('В новой базе уже есть таблицы сайта. Для переноса используйте пустую базу. Существующие данные не изменены.');
            $state['map'][$table['name']]=$mysql?'gr_tmp_'.$id.'_'.$index:$table['name'];
        }
        grace_transfer_save($directory.'/data/.grace-restore-owner.php',['id'=>$id]);
        grace_transfer_save($directory.'/state.php',$state);grace_transfer_save($pointer,['directory'=>$directory]);
    } catch (Throwable $error) { unset($pdo);grace_transfer_remove($directory);throw $error; }
    return $state;
}
function grace_restore_schema(array &$state,array $manifest,PDO $pdo): void {
    if ($state['table_index']>=count($manifest['tables'])) { $state['status']='database';return; }
    $table=$manifest['tables'][$state['table_index']];$target=$state['map'][$table['name']];$mysql=$state['database']['driver']==='mysql';
    if (!grace_restore_exists($pdo,$target,$mysql)) {
        if (preg_match('/\b(?:FOREIGN KEY|TRIGGER|DEFINER)\b/i',$table['sql'])) throw new RuntimeException('Нестандартные связи таблиц требуют восстановления средствами хостинга.');
        $name=preg_quote($table['name'],'/');$count=0;
        $sql=preg_replace('/\ACREATE TABLE\s+(?:IF NOT EXISTS\s+)?(?:`'.$name.'`|"'.$name.'"|'.$name.')(?=\s|\()/i','CREATE TABLE '.grace_transfer_identifier($target),$table['sql'],1,$count);
        if ($count!==1) throw new RuntimeException('Не удалось проверить структуру таблицы.');
        $pdo->exec($sql);
    }
    $state['table_index']++;
}
function grace_restore_rows(array &$state,array $manifest,PDO $pdo): void {
    if ($state['part_index']>=count($manifest['parts'])) { $state['status']='files';return; }
    $part=$manifest['parts'][$state['part_index']];$path=grace_restore_payload($part['payload']);
    if (!hash_equals($part['sha256'],hash_file('sha256',$path))) throw new RuntimeException('Контрольная сумма базы не совпала. Распакуйте исходный архив заново.');
    $data=grace_transfer_load($path);$tables=array_column($manifest['tables'],null,'name');$table=$tables[$part['table']] ?? null;
    if (!$table || ($data['table'] ?? '')!==$table['name'] || count($data['rows'] ?? [])!==$part['rows']) throw new RuntimeException('Повреждён фрагмент базы данных.');
    $columns=$table['columns'];$quoted=array_map('grace_transfer_identifier',$columns);$mysql=$state['database']['driver']==='mysql';
    $updates=[];foreach ($quoted as $column) $updates[]=$column.'='.($mysql?'VALUES('.$column.')':'excluded.'.$column);
    $sql='INSERT INTO '.grace_transfer_identifier($state['map'][$table['name']]).' ('.implode(',',$quoted).') VALUES ('.implode(',',array_fill(0,count($columns),'?')).')'.($mysql?' ON DUPLICATE KEY UPDATE ':' ON CONFLICT('.implode(',',array_map('grace_transfer_identifier',$table['primary'])).') DO UPDATE SET ').implode(',',$updates);
    $insert=$pdo->prepare($sql);$pdo->beginTransaction();
    try {
        foreach ($data['rows'] as $row) {
            if (array_diff($columns,array_keys($row)) || array_diff(array_keys($row),$columns)) throw new RuntimeException('Не совпадают поля таблицы.');
            $insert->execute(array_map(fn($column)=>$row[$column],$columns));
        }
        $pdo->commit();
    } catch (Throwable $error) { if ($pdo->inTransaction()) $pdo->rollBack();throw $error; }
    $state['part_index']++;
}
function grace_restore_files(array &$state,array $manifest): void {
    if ($state['file_index']>=count($manifest['files'])) { $state['status']='verify';return; }
    $file=$manifest['files'][$state['file_index']];$relative=grace_transfer_path($file['path']);$sourcePath=grace_restore_payload($file['payload']);
    $target=$state['directory'].'/data/'.$relative;
    if (!is_dir(dirname($target)) && !mkdir(dirname($target),0700,true)) throw new RuntimeException('Не удалось создать папку фотографий.');
    $source=fopen($sourcePath,'rb');$output=fopen($target,'c+b');
    try {
        if (fread($source,strlen(GRACE_TRANSFER_STUB))!==GRACE_TRANSFER_STUB) throw new RuntimeException('Поврежден файл фотографии.');
        fseek($source,strlen(GRACE_TRANSFER_STUB)+$state['file_offset']);ftruncate($output,$state['file_offset']);fseek($output,$state['file_offset']);
        $remaining=$file['size']-$state['file_offset'];
        if ($remaining>0) { $bytes=fread($source,min(2*1024*1024,$remaining));if ($bytes==='') throw new RuntimeException('Не удалось прочитать фотографию целиком.');grace_transfer_zip_write($output,$bytes);$state['file_offset']+=strlen($bytes); }
    } finally { fclose($source);fclose($output); }
    if ($state['file_offset']===$file['size']) {
        if (!hash_equals($file['sha256'],hash_file('sha256',$target))) throw new RuntimeException('Контрольная сумма фотографии не совпала. Распакуйте исходный архив заново.');
        @chmod($target,0600);$state['file_index']++;$state['file_offset']=0;
    }
}
function grace_restore_verify(array &$state,array $manifest,PDO $pdo): void {
    if ($state['verify_index']>=count($manifest['tables'])) { $state['status']='publish';return; }
    $table=$manifest['tables'][$state['verify_index']];$count=(int)$pdo->query('SELECT COUNT(*) FROM '.grace_transfer_identifier($state['map'][$table['name']]))->fetchColumn();
    if ($count!==$table['rows']) throw new RuntimeException('Не совпало количество записей в таблице «'.$table['name'].'». Перенос не завершён.');
    $state['verify_index']++;
}
function grace_restore_publish(array &$state,array $manifest,?PDO &$pdo): void {
    $mysql=$state['database']['driver']==='mysql';
    if (empty($state['db_published']) && $mysql) {
        $marker=$state['marker'];$staged=$marker.'_tmp';
        if (!grace_restore_exists($pdo,$marker,true)) {
            foreach ($state['map'] as $name=>$temporary) if (grace_restore_exists($pdo,$name,true)) throw new RuntimeException('В целевой базе появились таблицы сайта. Существующие данные не перезаписываются.');
            $pdo->exec('CREATE TABLE IF NOT EXISTS '.grace_transfer_identifier($staged).' (restore_id VARCHAR(24) PRIMARY KEY)');
            $insert=$pdo->prepare('INSERT INTO '.grace_transfer_identifier($staged).' (restore_id) VALUES (?) ON DUPLICATE KEY UPDATE restore_id=restore_id');$insert->execute([$state['id']]);
            $renames=[];foreach ($state['map'] as $name=>$temporary) $renames[]=grace_transfer_identifier($temporary).' TO '.grace_transfer_identifier($name);
            $renames[]=grace_transfer_identifier($staged).' TO '.grace_transfer_identifier($marker);$pdo->exec('RENAME TABLE '.implode(',',$renames));
        }
        $value=$pdo->query('SELECT restore_id FROM '.grace_transfer_identifier($marker))->fetchColumn();if ($value!==$state['id']) throw new RuntimeException('Не совпало подтверждение восстановления.');
        $state['db_published']=true;grace_transfer_save($state['directory'].'/state.php',$state);
    }
    // Close SQLite before atomically moving the complete private directory.
    $pdo=null;
    if (is_dir($state['directory'].'/data')) {
        if (iterator_count(new FilesystemIterator($state['data_dir'],FilesystemIterator::SKIP_DOTS))!==0) throw new RuntimeException('Целевая папка перестала быть пустой. Существующие файлы не перезаписываются.');
        if (!rmdir($state['data_dir']) || !rename($state['directory'].'/data',$state['data_dir'])) throw new RuntimeException('Не удалось подключить папку данных.');
    } else {
        $owner=grace_transfer_load($state['data_dir'].'/.grace-restore-owner.php');if (($owner['id'] ?? '')!==$state['id']) throw new RuntimeException('Не совпало подтверждение папки данных.');
    }
    $config=$manifest['config'];$config['database']=$state['database'];$config['data_dir']=$state['data_dir'];$config['site_url']=$state['site_url'];$config['installed']=true;$config['migration_mail_paused']=true;
    grace_transfer_write(GRACE_ROOT.'/config.php',"<?php\nreturn ".var_export($config,true).";\n");
    if ($mysql) {
        $published=$state;$published['directory']=dirname($state['data_dir']);$db=$state['database'];
        $connection=new PDO('mysql:host='.$db['host'].';port='.$db['port'].';dbname='.$db['name'].';charset=utf8mb4',$db['user'],$db['password'],[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION]);
        $connection->exec('DROP TABLE IF EXISTS '.grace_transfer_identifier($state['marker']));unset($connection);
    }
    $state['status']='complete';grace_transfer_save($state['directory'].'/state.php',$state);
    @unlink($state['data_dir'].'/.grace-restore-owner.php');
    grace_transfer_remove(GRACE_ROOT.'/grace-backup');
    @unlink(GRACE_ROOT.'/grace-restore-state.php');@unlink(GRACE_ROOT.'/grace-restore-key.php');
    grace_transfer_remove($state['directory']);
}
function grace_restore_work(array $manifest): array {
    $pointer=grace_transfer_load(GRACE_ROOT.'/grace-restore-state.php');$directory=$pointer['directory'];
    $mutex=fopen($directory.'/work.lock','c');if (!flock($mutex,LOCK_EX|LOCK_NB)) { fclose($mutex);return grace_transfer_load($directory.'/state.php'); }
    try {
        $state=grace_transfer_load($directory.'/state.php');$pdo=null;$deadline=microtime(true)+1.2;$budget=0;
        do {
            if (in_array($state['status'],['schema','database','verify'],true)) $pdo ??= grace_restore_pdo($state);
            if ($state['status']==='schema') grace_restore_schema($state,$manifest,$pdo);
            elseif ($state['status']==='database') grace_restore_rows($state,$manifest,$pdo);
            elseif ($state['status']==='files') { grace_restore_files($state,$manifest);$budget+=2*1024*1024; }
            elseif ($state['status']==='verify') grace_restore_verify($state,$manifest,$pdo);
            elseif ($state['status']==='publish') { if ($state['database']['driver']==='mysql') $pdo ??= grace_restore_pdo($state);grace_restore_publish($state,$manifest,$pdo);break; }
            grace_transfer_save($directory.'/state.php',$state);
        } while (microtime(true)<$deadline && $budget<8*1024*1024);
        return $state;
    } finally { unset($pdo);flock($mutex,LOCK_UN);fclose($mutex); }
}

header('Cache-Control: no-store');header('X-Content-Type-Options: nosniff');header('X-Robots-Tag: noindex, nofollow');
if (!is_file(GRACE_ROOT.'/grace-restore-key.php') || !is_file(GRACE_ROOT.'/grace-backup/manifest.php')) { http_response_code(404);exit; }
if (($_SERVER['REQUEST_METHOD'] ?? 'GET')==='POST') {
    try {
        if ((int)($_SERVER['CONTENT_LENGTH'] ?? 0)>16384) throw new RuntimeException('Слишком большой запрос.');
        $raw=(string)file_get_contents('php://input',false,null,0,16385);
        if (strlen($raw)>16384) throw new RuntimeException('Слишком большой запрос.');
        $input=json_decode($raw,true,32,JSON_THROW_ON_ERROR);
        if (!defined('GRACE_RESTORE_AUTH')) define('GRACE_RESTORE_AUTH',true);
        $key=require GRACE_ROOT.'/grace-restore-key.php';
        if (!is_array($input) || !is_string($input['key'] ?? null) || !is_string($key) || !hash_equals($key,$input['key'])) grace_restore_json(['error'=>'Неверный код восстановления. Откройте grace-restore-key.php через файловый менеджер хостинга.'],403);
        $origin=$_SERVER['HTTP_ORIGIN'] ?? '';$host=$_SERVER['HTTP_HOST'] ?? '';
        if ($origin!=='' && strtolower((string)parse_url($origin,PHP_URL_HOST).(parse_url($origin,PHP_URL_PORT)?':'.parse_url($origin,PHP_URL_PORT):''))!==strtolower($host)) grace_restore_json(['error'=>'Недопустимый источник запроса.'],403);
        $manifest=grace_restore_manifest();$action=$input['action'] ?? '';
        if ($action==='inspect') {
            $driver=$manifest['config']['database']['driver'];$resume=is_file(GRACE_ROOT.'/grace-restore-state.php');
            grace_restore_json(['driver'=>$driver,'created_at'=>$manifest['created_at'],'tables'=>count($manifest['tables']),'files'=>count($manifest['files']),'data_dir'=>dirname(GRACE_ROOT).'/grace-models-data-'.substr(hash('sha256',GRACE_ROOT),0,10),'site_url'=>$manifest['config']['site_url'],'resume'=>$resume]);
        }
        if ($action==='start') grace_restore_json(grace_restore_public(grace_restore_start($input,$manifest)));
        if ($action==='work') grace_restore_json(grace_restore_public(grace_restore_work($manifest)));
        throw new RuntimeException('Неизвестное действие.');
    } catch (Throwable $error) {
        $message=$error instanceof PDOException?'Не удалось подключить или восстановить базу. Проверьте новые реквизиты, права пользователя и совместимость версии MySQL. Исходная копия сохранена.':$error->getMessage();
        grace_restore_json(['error'=>$message],400);
    }
}
$nonce=bin2hex(random_bytes(16));header("Content-Security-Policy: default-src 'self'; script-src 'nonce-$nonce'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'");
?><!doctype html>
<html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Grace Models — восстановление</title>
<style>body{margin:0;background:#f6f5f1;color:#24251f;font:16px/1.6 Arial,sans-serif}main{max-width:760px;margin:6vh auto;padding:32px}h1{font-size:clamp(28px,5vw,46px);line-height:1.15;font-weight:400}h2{font-size:23px}label{display:block;margin:18px 0 6px}input{box-sizing:border-box;width:100%;padding:13px;border:1px solid #c9cbbf;border-radius:4px;background:#fff;font:inherit}button,.button{display:inline-block;margin-top:24px;padding:14px 22px;background:#24251f;border:0;border-radius:5px;color:#fff;text-decoration:none;font:inherit;cursor:pointer}button:disabled{opacity:.55;cursor:wait}.error{color:#a22;white-space:pre-wrap}.note{color:#62665a}.grid{display:grid;grid-template-columns:1fr 1fr;gap:0 20px}[hidden]{display:none!important}.panel{padding:24px;background:white;border:1px solid #dfe0d8;margin-top:24px}progress{width:100%;height:18px}@media(max-width:550px){main{padding:20px}.grid{grid-template-columns:1fr}.panel{padding:18px}}</style>
<main><p>GRACE MODELS</p><h1>Восстановление сайта</h1><p>Перенесём записи, фотографии и настройки. Имя базы, пользователь и пароль могут отличаться от старого аккаунта.</p>
<form id="unlock" class="panel"><label for="key">Код восстановления</label><input id="key" type="password" required maxlength="64" autocomplete="off"><p class="note">В файловом менеджере откройте grace-restore-key.php и скопируйте код между кавычками после return.</p><button>Открыть резервную копию</button></form>
<form id="target" class="panel" hidden><h2>Новый аккаунт хостинга</h2><p id="summary"></p><div id="mysql"><div class="grid"><div><label for="db_host">Сервер базы данных</label><input id="db_host" name="db_host" value="localhost" required></div><div><label for="db_port">Порт</label><input id="db_port" name="db_port" type="number" value="3306" min="1" max="65535" required></div></div><label for="db_name">Новое имя пустой базы</label><input id="db_name" name="db_name" required autocomplete="off"><label for="db_user">Новый пользователь базы</label><input id="db_user" name="db_user" required autocomplete="off"><label for="db_password">Пароль пользователя базы</label><input id="db_password" name="db_password" type="password" autocomplete="new-password"></div><label for="data_dir">Полный путь к новой пустой папке данных</label><input id="data_dir" name="data_dir" required><p class="note">Папка находится вне папки сайта. В неё будут перенесены фотографии и приватные данные.</p><label for="site_url">Адрес сайта после переноса</label><input id="site_url" name="site_url" type="url" required><p>Существующие таблицы и файлы не перезаписываются. Используйте пустую базу и пустую папку. До завершения проверки отправка почты будет приостановлена.</p><button id="start">Восстановить сайт</button></form>
<section id="progress-panel" class="panel" hidden><h2 id="stage">Подготовка</h2><progress id="progress" max="100"></progress><p id="counts"></p><button id="resume" hidden>Продолжить восстановление</button></section><p id="error" class="error" role="alert"></p><section id="complete" class="panel" hidden><h2>Сайт восстановлен</h2><p>Вход администратора, настройки, записи и фотографии сохранены. Проверьте сайт. После остановки старой копии откройте в админке «Резервная копия» и нажмите «Включить отправку почты».</p><a id="admin-link" class="button">Открыть админку</a></section></main>
<script nonce="<?=htmlspecialchars($nonce,ENT_QUOTES)?>">
let restoreKey='',busy=false;
const $=id=>document.getElementById(id);
async function request(action,values={}){const response=await fetch(location.pathname,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,key:restoreKey,...values})});let result;try{result=await response.json()}catch{throw Error('Не удалось прочитать ответ хостинга. Проверьте журнал PHP и повторите продолжение восстановления.')}if(!response.ok)throw Error(result.error||'Не удалось выполнить восстановление');return result}
function show(state){$('stage').textContent=state.label;$('counts').textContent=`Фрагменты базы: ${state.parts_done} из ${state.parts_total}. Файлы: ${state.files_done} из ${state.files_total}.`;$('progress').value=state.status==='complete'?100:Math.min(95,5+90*(state.parts_done+state.files_done)/Math.max(1,state.parts_total+state.files_total));if(state.status==='complete'){$('complete').hidden=false;$('progress-panel').hidden=true;$('admin-link').href=state.admin_path;restoreKey='';return true}return false}
async function run(){if(busy)return;busy=true;$('error').textContent='';$('resume').hidden=true;try{while(true){const state=await request('work');if(show(state))break;await new Promise(resolve=>setTimeout(resolve,150))}}catch(error){$('error').textContent=error.message;$('resume').hidden=false}finally{busy=false}}
$('unlock').onsubmit=async event=>{event.preventDefault();restoreKey=$('key').value;const button=$('unlock').querySelector('button');button.disabled=true;$('error').textContent='';try{const info=await request('inspect');$('unlock').hidden=true;$('key').value='';$('summary').textContent=`База: ${info.driver==='mysql'?'MySQL/MariaDB':'SQLite'}. Таблиц: ${info.tables}. Файлов данных: ${info.files}.`;$('data_dir').value=info.data_dir;$('site_url').value=info.site_url;$('mysql').hidden=info.driver!=='mysql';for(const input of $('mysql').querySelectorAll('input'))input.disabled=info.driver!=='mysql';if(info.resume){$('progress-panel').hidden=false;run()}else $('target').hidden=false}catch(error){$('error').textContent=error.message}finally{button.disabled=false}};
$('target').onsubmit=async event=>{event.preventDefault();$('start').disabled=true;$('error').textContent='';try{const state=await request('start',Object.fromEntries(new FormData($('target'))));$('db_password').value='';$('target').hidden=true;$('progress-panel').hidden=false;show(state);run()}catch(error){$('error').textContent=error.message;$('start').disabled=false}};$('resume').onclick=run;
window.addEventListener('beforeunload',event=>{if(busy){event.preventDefault();event.returnValue=''}});
</script></html>
