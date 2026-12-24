// Shared by the Photo page and the authenticated openfilm editor-origin host.
export function videoActions({projectId,csrf,photoOrigin=location.origin,getData,onChoice}) {
 const path=`${photoOrigin}/api/projects/${encodeURIComponent(projectId)}`;
 const sameOrigin=typeof location!=='undefined'&&photoOrigin===location.origin;
 async function sendRequest(url,init,skipApproval){
  const method=String(init.method||'GET').toUpperCase();
  if(skipApproval||method==='GET'||method==='HEAD')return fetch(url,init);
  if(!sameOrigin||typeof document==='undefined'||typeof HTMLDialogElement==='undefined'){
   const response=await fetch(url,init);
   if(response.status===428)throw Object.assign(new Error('请回制作台确认'),{status:428,code:'approval_required'});
   return response;
  }
  const {withApproval}=await import('./ui/approval.js');
  return withApproval(key=>fetch(url,{...init,headers:{...init.headers,'Idempotency-Key':key}}),{csrf});
 }
 async function request(url,{skipApproval=false,...options}={}){const response=await sendRequest(url,{...options,headers:{'X-Content-OS-CSRF':csrf,...options.headers}},skipApproval);const body=await response.json();if(!response.ok||!body.ok){const error=new Error(response.status===428?'请回制作台确认':(body.error?.message||'操作失败，请重试'));error.code=body.error?.code;error.status=response.status;throw error;}return body;}
 const identity=()=>({identity:getData().identity,expectedRevision:getData().projectRevision});
 return {photoOrigin,choose:async choice=>{const r=await request(path,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({expectedRevision:getData().projectRevision,videoEditor:choice})});onChoice?.(r.videoEditor);return r.videoEditor;},
 refresh:async()=>{const r=await request(path);Object.assign(getData(),r.videoHandoff);return r.videoHandoff;},
 command:async(op,extra={})=>{const r=await request(path+'/video-workflow',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...identity(),op,...extra})});Object.assign(getData(),r.videoHandoff);return r.videoHandoff;},
 upload:async file=>{const r=await request(path+'/video-return',{method:'POST',skipApproval:true,headers:{'Content-Type':file.type||'video/mp4','X-Video-Identity':JSON.stringify(identity())},body:file});Object.assign(getData(),r.videoHandoff);return r.videoHandoff;},
 srt:async()=>{const response=await fetch(path+'/video-subtitles');if(!response.ok)throw new Error('字幕尚未生成');const url=URL.createObjectURL(await response.blob()),a=document.createElement('a');a.href=url;a.download='subtitles.srt';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
 };
}
