const escape=value=>String(value??'').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const active=job=>!['ready','failed','cancelled'].includes(job.status);
const size=bytes=>new Intl.NumberFormat('ru-RU',{maximumFractionDigits:1}).format(bytes/1024/1024)+' МБ';
const listeners=new Set();let running=null;
const publish=job=>{for(const listener of listeners)listener(job)};

export function renderBackupJob(job){
  const ready=job.status==='ready',working=active(job),percent=ready?100:Math.min(99,Math.round(100*job.bytes_done/Math.max(1,job.bytes_total)));
  return `<section class="panel backup-job"><h2>${escape(job.label)}</h2><p>${escape(new Date(job.created_at).toLocaleString('ru-RU',{timeZone:'Europe/Moscow'}))}</p>${working?`<progress max="100" value="${percent}" aria-label="Создание резервной копии"></progress><p role="status">Файлы: ${job.files_done} из ${job.files_total}. Скопировано ${size(job.bytes_done)}.</p>`:''}${job.error?`<p class="error" role="alert">${escape(job.error)}</p>`:''}${ready?`<p>Размер архива: ${size(job.size)}. Доступен для скачивания 24 часа.</p><a class="btn" href="${escape(job.download_url)}" download>Скачать полный бэкап</a>`:''}${working?`<button class="btn secondary" data-backup-cancel="${escape(job.id)}">Отменить создание</button>`:''}${ready?`<button class="btn secondary" data-backup-cancel="${escape(job.id)}">Удалить копию с хостинга</button>`:''}</section>`;
}
async function runBackup(api,id,download){
  if(running)return running;
  running=(async()=>{try{while(true){const job=await api('backups/'+id+'/work',{method:'POST',body:{}});publish(job);if(!active(job)){if(download&&job.status==='ready'){const link=document.createElement('a');link.href=job.download_url;link.download=job.filename;link.click()}return job}await new Promise(resolve=>setTimeout(resolve,150))}}finally{running=null}})();
  return running;
}
export function mountBackupEditor(root,context){
  root.innerHTML=`<section class="panel"><h2>Полный бэкап сайта</h2><p>В архив войдут файлы сайта, база данных, фотографии моделей и заявок, тексты, меню, футер, формы, переводы и настройки входа.</p><p>На время создания копии приём заявок и сохранение изменений будут приостановлены. Каталог останется доступен. Держите эту страницу открытой до готовности архива.</p><button class="btn" id="backup-create">Создать полный бэкап</button><a class="subtle-link" href="/api/studio/export">Экспорт записей в JSON</a><p class="note-hint">Архив содержит персональные данные и реквизиты подключения. Храните его на компьютере или в закрытом хранилище.</p></section><div id="migration-mail"></div><p id="backup-error" class="error" role="alert"></p><div id="backup-jobs"></div><section class="panel"><h2>Перенос на другой аккаунт NIC.ru</h2><ol><li>Скачайте архив. На новом аккаунте загрузите ZIP в закрытую папку вне папки сайта и распакуйте содержимое в пустую папку нового сайта.</li><li>Откройте на новом сайте <strong>/grace-restore.php</strong>. Код восстановления находится в файле <strong>grace-restore-key.php</strong>; откройте его через файловый менеджер.</li><li>Введите новые имя базы, пользователя, пароль и путь к пустой папке данных вне папки сайта. Настройки и вход администратора сохранятся.</li><li>Проверьте новую копию, затем переключите домен. После остановки старой копии включите отправку почты в этом разделе.</li></ol><p>DNS, сертификаты, почтовые ящики с письмами и задания планировщика переносятся отдельно через панель хостинга.</p></section>`;
  const $=selector=>root.querySelector(selector);const jobs=new Map();let mailPaused=false;
  function draw(){if(!root.isConnected)return;$('#backup-jobs').innerHTML=[...jobs.values()].sort((a,b)=>b.created_at.localeCompare(a.created_at)).map(renderBackupJob).join('');$('#backup-create').disabled=[...jobs.values()].some(active);$('#migration-mail').innerHTML=mailPaused?'<section class="panel"><h2>Почта после переноса приостановлена</h2><p>Сначала проверьте сайт и остановите старую копию, чтобы письма не отправлялись с двух аккаунтов одновременно.</p><button class="btn" id="migration-mail-enable">Включить отправку почты</button></section>':''}
  const listener=job=>{if(!root.isConnected){listeners.delete(listener);return}jobs.set(job.id,job);draw()};listeners.add(listener);
  const failure=error=>{if(root.isConnected){$('#backup-error').textContent=error.message;$('#backup-create').disabled=false}};
  async function refresh(){const data=await context.api('backups');mailPaused=data.mail_paused;jobs.clear();for(const job of data.jobs)jobs.set(job.id,job);draw();const pending=data.jobs.find(active);if(pending)runBackup(context.api,pending.id,false).catch(failure)}
  root.onclick=async event=>{
    const create=event.target.closest('#backup-create'),cancel=event.target.closest('[data-backup-cancel]'),enable=event.target.closest('#migration-mail-enable');
    if(!create&&!cancel&&!enable)return;
    $('#backup-error').textContent='';event.target.disabled=true;
    try{
      if(create){const job=await context.api('backups',{method:'POST',body:{}});listener(job);await runBackup(context.api,job.id,true)}
      if(cancel){listener(await context.api('backups/'+cancel.dataset.backupCancel+'/cancel',{method:'POST',body:{}}));context.toast('Копирование остановлено, исходные данные сохранены')}
      if(enable){await context.api('backups/activate-mail',{method:'POST',body:{}});mailPaused=false;draw();context.toast('Отправка почты включена')}
    }catch(error){failure(error)}
  };
  refresh().catch(failure);
}
