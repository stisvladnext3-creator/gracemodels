"""Check streaming ZIP output with Python's independent ZIP/ZIP64 reader."""
import argparse,os,subprocess,tempfile,zipfile
from pathlib import Path
parser=argparse.ArgumentParser();parser.add_argument('--php',default='php');parser.add_argument('--ini',default='');parser.add_argument('--library-path',default='');args=parser.parse_args()
env=os.environ.copy()
if args.library_path:env['LD_LIBRARY_PATH']=args.library_path
code=r'''
define('GRACE_ROOT',$argv[1]);require GRACE_ROOT.'/app/transfer.php';
foreach (['../secret','/absolute','C:/drive','bad\\name',"nul\0name",'dir/./file'] as $name) {
    $rejected=false;try { grace_transfer_path($name); }catch (RuntimeException) { $rejected=true; }
    if (!$rejected) throw new RuntimeException('Unsafe ZIP name accepted');
}
foreach ([0,1,7,65536,2097153] as $length) {
    $bytes=$length?random_bytes($length):'';$crc=0;
    for ($offset=0;$offset<$length;$offset+=999) { $chunk=substr($bytes,$offset,999);$crc=grace_transfer_crc_combine($crc,crc32($chunk),strlen($chunk)); }
    if ($crc!==crc32($bytes)) throw new RuntimeException('CRC mismatch');
}
foreach ([false,true] as $large) {
    $stream=fopen($argv[2].($large?'/large.zip':'/small.zip'),'w+b');if ($large) fseek($stream,0x100000020);
    $records=[];
    foreach (['фото.bin'=>str_repeat("\x00\xffDATA",10000),'empty.txt'=>''] as $name=>$content) {
        $entry=grace_transfer_zip_begin($stream,['name'=>$name,'size'=>strlen($content),'mtime'=>time(),'mode'=>0600]);
        foreach (str_split($content,999) as $chunk) grace_transfer_zip_data($stream,$entry,$chunk);
        $records[]=grace_transfer_zip_end($stream,$entry);
    }
    $start=ftell($stream);foreach ($records as $entry) grace_transfer_zip_central($stream,$entry);grace_transfer_zip_finish($stream,count($records),$start);fclose($stream);
}
'''
with tempfile.TemporaryDirectory(prefix='grace-zip-') as temporary:
    subprocess.run([args.php,'-c',args.ini,'-r',code,str(Path(__file__).resolve().parents[1]),temporary],env=env,check=True)
    for name in ['small.zip','large.zip']:
        with zipfile.ZipFile(Path(temporary)/name) as archive:
            assert archive.testzip() is None
            assert archive.read('фото.bin')==b'\x00\xffDATA'*10000
            assert archive.read('empty.txt')==b''
            assert (archive.getinfo('фото.bin').external_attr>>16)&0o777==0o600
print('PASS streaming ZIP, ZIP64 offsets, CRC32, binary/Unicode/empty files and safe paths')
