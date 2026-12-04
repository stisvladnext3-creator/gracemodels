<?php
declare(strict_types=1);
if (!defined('GRACE_ROOT')) { http_response_code(404); exit; }

const GRACE_TRANSFER_FORMAT = 1;
const GRACE_TRANSFER_STUB = "<?php http_response_code(404); exit; __halt_compiler();\n";

function grace_transfer_path(string $path): string {
    if ($path==='' || preg_match('/[\x00-\x1f]/',$path) || str_contains($path,'\\') || str_starts_with($path,'/') || preg_match('/^[a-zA-Z]:/',$path) || preg_match('#(?:^|/)\.\.?(?:/|$)#',$path)) throw new RuntimeException('Небезопасный путь в резервной копии.');
    return $path;
}
function grace_transfer_write(string $path, string $content): void {
    $temporary=$path.'.tmp-'.bin2hex(random_bytes(6));
    if (file_put_contents($temporary,$content,LOCK_EX)!==strlen($content)) { @unlink($temporary);throw new RuntimeException('Не удалось записать файл. Проверьте свободное место и права PHP.'); }
    @chmod($temporary,0600);
    if (!rename($temporary,$path)) { @unlink($temporary);throw new RuntimeException('Не удалось сохранить файл.'); }
}
function grace_transfer_save(string $path, array $value): void {
    grace_transfer_write($path,GRACE_TRANSFER_STUB.json_encode($value,JSON_UNESCAPED_UNICODE|JSON_UNESCAPED_SLASHES|JSON_THROW_ON_ERROR));
}
function grace_transfer_load(string $path): array {
    $stream=@fopen($path,'rb');if (!$stream) throw new RuntimeException('Файл резервной копии недоступен.');
    try {
        if (fread($stream,strlen(GRACE_TRANSFER_STUB))!==GRACE_TRANSFER_STUB) throw new RuntimeException('Неизвестный формат резервной копии.');
        $body=stream_get_contents($stream,24*1024*1024+1);
        if (strlen($body)>24*1024*1024) throw new RuntimeException('Слишком большой служебный файл резервной копии.');
        $value=json_decode($body,true,128,JSON_THROW_ON_ERROR);
        if (!is_array($value)) throw new RuntimeException('Поврежден служебный файл резервной копии.');
        return $value;
    } finally { fclose($stream); }
}
function grace_transfer_remove(string $directory): void {
    if (!is_dir($directory) || is_link($directory)) return;
    $iterator=new RecursiveIteratorIterator(new RecursiveDirectoryIterator($directory,FilesystemIterator::SKIP_DOTS),RecursiveIteratorIterator::CHILD_FIRST);
    foreach ($iterator as $file) {
        if ($file->isDir() && !$file->isLink()) { if (!rmdir($file->getPathname())) throw new RuntimeException('Не удалось очистить временную папку.'); }
        elseif (!unlink($file->getPathname())) throw new RuntimeException('Не удалось удалить временный файл.');
    }
    if (!rmdir($directory)) throw new RuntimeException('Не удалось удалить временную папку.');
}
function grace_transfer_identifier(string $name): string {
    if (!preg_match('/^[a-zA-Z0-9_]{1,64}$/',$name)) throw new RuntimeException('Некорректное имя таблицы или поля.');
    return '`'.$name.'`';
}

// Combine two standard CRC32 values using the CRC polynomial over GF(2).
// Keeping the numeric checksum lets ZIP generation resume in another request.
function grace_transfer_crc_combine(int $first, int $second, int $length): int {
    if ($length<=0) return $first;
    $times=static function(array $matrix,int $vector): int { $sum=0;$index=0;while ($vector!==0) { if ($vector&1) $sum^=$matrix[$index];$vector>>=1;$index++; }return $sum; };
    $square=static function(array $matrix) use ($times): array { $result=[];for ($i=0;$i<32;$i++) $result[]=$times($matrix,$matrix[$i]);return $result; };
    $odd=[0xedb88320];$row=1;for ($i=1;$i<32;$i++) { $odd[$i]=$row;$row<<=1; }
    $even=$square($odd);$odd=$square($even);
    do {
        $even=$square($odd);if ($length&1) $first=$times($even,$first);$length>>=1;if (!$length) break;
        $odd=$square($even);if ($length&1) $first=$times($odd,$first);$length>>=1;
    } while ($length);
    return ($first^$second)&0xffffffff;
}
function grace_transfer_zip_write($stream,string $bytes): void {
    $offset=0;$length=strlen($bytes);
    while ($offset<$length) { $written=fwrite($stream,substr($bytes,$offset));if (!$written) throw new RuntimeException('Недостаточно места для архива.');$offset+=$written; }
}
function grace_transfer_dos_time(int $timestamp): array {
    $date=getdate(max(315532800,min(4354819199,$timestamp)));
    return [($date['hours']<<11)|($date['minutes']<<5)|($date['seconds']>>1),(($date['year']-1980)<<9)|($date['mon']<<5)|$date['mday']];
}
function grace_transfer_zip_begin($stream,array $entry): array {
    $name=grace_transfer_path($entry['name']);[$time,$date]=grace_transfer_dos_time($entry['mtime']);
    $size=$entry['size'];$large=$size>=0xffffffff;$extra=$large?pack('vvPP',1,16,$size,$size):'';
    $entry=[...$entry,'offset'=>ftell($stream),'time'=>$time,'date'=>$date,'crc'=>0,'written'=>0,'large'=>$large];
    grace_transfer_zip_write($stream,pack('VvvvvvVVVvv',0x04034b50,$large?45:20,0x808,0,$time,$date,0,$large?0xffffffff:0,$large?0xffffffff:0,strlen($name),strlen($extra)).$name.$extra);
    return $entry;
}
function grace_transfer_zip_data($stream,array &$entry,string $bytes): void {
    grace_transfer_zip_write($stream,$bytes);
    $entry['crc']=grace_transfer_crc_combine($entry['crc'],crc32($bytes),strlen($bytes));$entry['written']+=strlen($bytes);
}
function grace_transfer_zip_end($stream,array $entry): array {
    if ($entry['written']!==$entry['size']) throw new RuntimeException('Размер файла изменился во время копирования. Создайте копию заново.');
    grace_transfer_zip_write($stream,$entry['large']?pack('VVPP',0x08074b50,$entry['crc'],$entry['size'],$entry['size']):pack('VVVV',0x08074b50,$entry['crc'],$entry['size'],$entry['size']));
    return $entry;
}
function grace_transfer_zip_central($stream,array $entry): void {
    $large=$entry['large'];$largeOffset=$entry['offset']>=0xffffffff;
    $payload=($large?pack('PP',$entry['size'],$entry['size']):'').($largeOffset?pack('P',$entry['offset']):'');
    $extra=$payload!==''?pack('vv',1,strlen($payload)).$payload:'';$name=$entry['name'];
    $attributes=(0100000|($entry['mode'] ?? 0644))<<16;
    grace_transfer_zip_write($stream,pack('VvvvvvvVVVvvvvvVV',0x02014b50,0x031e,($large||$largeOffset)?45:20,0x808,0,$entry['time'],$entry['date'],$entry['crc'],$large?0xffffffff:$entry['size'],$large?0xffffffff:$entry['size'],strlen($name),strlen($extra),0,0,0,$attributes,$largeOffset?0xffffffff:$entry['offset']).$name.$extra);
}
function grace_transfer_zip_finish($stream,int $count,int $centralOffset): void {
    $end=ftell($stream);$length=$end-$centralOffset;$large=$count>=0xffff || $length>=0xffffffff || $centralOffset>=0xffffffff;
    if ($large) {
        grace_transfer_zip_write($stream,pack('VPvvVVPPPP',0x06064b50,44,45,45,0,0,$count,$count,$length,$centralOffset));
        grace_transfer_zip_write($stream,pack('VVPV',0x07064b50,0,$end,1));
    }
    grace_transfer_zip_write($stream,pack('VvvvvVVv',0x06054b50,0,0,$large?0xffff:$count,$large?0xffff:$count,$large?0xffffffff:$length,$large?0xffffffff:$centralOffset,0));
}
