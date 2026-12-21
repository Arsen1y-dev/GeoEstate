import { useState } from 'react';
import { Download, Upload } from 'lucide-react';
import { exportLocalBackup, importLocalBackup } from '../utils/localBackup';
export function LocalBackup(){
  const [message,setMessage]=useState(''),[file,setFile]=useState<File>(),[complete,setComplete]=useState(false);
  function download(){
    try{
      const payload=JSON.stringify(exportLocalBackup(),null,2);const url=URL.createObjectURL(new Blob([payload],{type:'application/json'}));
      const link=document.createElement('a');link.href=url;link.download='GeoEstate-backup.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),2000);
      setMessage('Копия сохранена в файле. В ней могут быть личные адреса и расчёты; не передавайте её незнакомым людям.');
    }catch{setMessage('Не удалось прочитать локальные данные.')}
  }
  async function restore(){
    if(!file)return;
    try{if(file.size>8_000_000)throw Error('Файл слишком большой.');const result=importLocalBackup(await file.text());
      setComplete(true);setMessage(`Добавлено: объявлений ${result.offers}, оценок ${result.estimates}, истории ${result.history}, черновиков ${result.drafts}. Существующие записи сохранены.${result.historySkipped?` Пропущено по лимиту истории: ${result.historySkipped}.`:''} Обновите страницу для применения.`);
    }catch(error){setComplete(false);setMessage(error instanceof Error?error.message:'Не удалось импортировать.')}
  }
  return <section className="app-menu-data" aria-label="Резервная копия"><h3>Мои данные</h3><p>Перенесите избранное, историю оценок, черновики и тему в другой браузер или на HTTPS. Файл не отправляется на сервер.</p>
    <button className="app-menu-row" type="button" onClick={download}><Download size={18} aria-hidden="true"/>Скачать копию</button>
    <label className="block valuation-help" htmlFor="local-backup-file">Восстановить из файла</label><input id="local-backup-file" type="file" accept=".json,application/json" className="w-full text-sm" onChange={event=>{setFile(event.target.files?.[0]);setComplete(false);setMessage('');}}/>
    <button className="app-menu-row" type="button" disabled={!file||complete} onClick={()=>void restore()}><Upload size={18} aria-hidden="true"/>Добавить записи</button>
    {message&&<p role="status">{message}</p>}{complete&&<button type="button" className="control-button" onClick={()=>window.location.reload()}>Обновить страницу</button>}</section>;
}
