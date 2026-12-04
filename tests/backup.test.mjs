import test from 'node:test';
import assert from 'node:assert/strict';
import { renderBackupJob } from '../public/backup-editor.js';
const job={id:'ab'.repeat(16),status:'archive',label:'Копируем файлы',created_at:'2026-12-04T12:00:00Z',bytes_done:50,bytes_total:100,files_done:2,files_total:4};
test('a running backup exposes progress and cancellation before download is available',()=>{
  const html=renderBackupJob(job);
  assert.match(html,/value="50"/);assert.match(html,/2 из 4/);assert.match(html,/data-backup-cancel/);assert.doesNotMatch(html,/Скачать полный бэкап/);
});
test('a completed backup provides an archive download and explains temporary retention',()=>{
  const html=renderBackupJob({...job,status:'ready',label:'Архив готов',size:1024*1024,download_url:'/api/studio/backups/'+job.id+'/download'});
  assert.match(html,/download>Скачать полный бэкап/);assert.match(html,/24 часа/);assert.match(html,/Удалить копию с хостинга/);assert.doesNotMatch(html,/<progress/);
});
test('backup failure text cannot inject markup and does not expose a false ready action',()=>{
  const html=renderBackupJob({...job,status:'failed',error:'<img src=x onerror=alert(1)>'});
  assert.match(html,/&lt;img/);assert.doesNotMatch(html,/<img|download>/);
});
