// Synthetic previews only. Connect to an isolated local headless Chrome on port 9337.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
(async()=>{
 const tabs=await(await fetch('http://127.0.0.1:9337/json')).json();const tab=tabs[0]||await(await fetch('http://127.0.0.1:9337/json/new?about:blank',{method:'PUT'})).json();
 const ws=new WebSocket(tab.webSocketDebuggerUrl);await new Promise(r=>ws.onopen=r);
 let id=0;const pending=new Map();ws.onmessage=e=>{const m=JSON.parse(e.data);if(m.id){const p=pending.get(m.id);pending.delete(m.id);m.error?p.reject(m.error):p.resolve(m.result)}};
 const send=(method,params={})=>new Promise((resolve,reject)=>{pending.set(++id,{resolve,reject});ws.send(JSON.stringify({id,method,params}))});
 const ev=async expression=>(await send('Runtime.evaluate',{expression,returnByValue:true})).result.value;
 try{
 for(const language of ['Hebrew','English'])for(const variant of ['offer','seat-offer'])for(const width of [320,390])for(const scale of [1,2]){
  let html=fs.readFileSync('tmp/customer-booking-preview/'+language+'-'+variant+'.html','utf8');
  // Model Gmail clients that discard head styles and unsupported properties.
  html=html.replace(/<style\b[^>]*>[\s\S]*?<\/style>/gi,'');
  html=html.replace(/(?:-webkit-|-ms-)?text-size-adjust:[^;"']*;?/gi,'');
  html=html.replace(/(?:justify-content|align-items|gap|grid-template-columns|flex|position):[^;"']*;?/gi,'');
  html=html.replace(/display:\s*(?:flex|grid)\s*;?/gi,'display:block;');
  html=html.replace(/font-size:\s*(\d+(?:\.\d+)?)px/gi,(_,size)=>'font-size:'+(Number(size)*scale)+'px');
  const file='tmp/customer-booking-preview/'+language+'-'+variant+'-mail-'+width+'-'+scale+'.html';fs.writeFileSync(file,html);
  await send('Emulation.setDeviceMetricsOverride',{width,height:844,deviceScaleFactor:1,mobile:true});
  await send('Page.navigate',{url:'file:///'+path.resolve(file).replaceAll('\\','/')});
  for(let i=0;i<30;i++){if(await ev('document.readyState==="complete" && !!document.querySelector(".customer-booking-guide")'))break;await new Promise(r=>setTimeout(r,100));}
  const result=await ev(`(()=>{const guide=document.querySelector('.customer-booking-guide'),button=document.querySelector('.customer-booking-button');const bounds=el=>{const b=el.getBoundingClientRect();return{x:b.left,right:b.right,width:b.width};};return{viewport:innerWidth,documentWidth:document.documentElement.scrollWidth,guide:bounds(guide),button:bounds(button),guideFont:getComputedStyle(guide.querySelector('p')).fontSize,buttonFont:getComputedStyle(button).fontSize};})()`);
  console.log(JSON.stringify({language,variant,width,scale,...result}));
  if(result.documentWidth>width+1)console.log(await ev(`JSON.stringify([...document.querySelectorAll('body *')].map(e=>({tag:e.tagName,cls:e.className,left:e.getBoundingClientRect().left,right:e.getBoundingClientRect().right,width:e.getBoundingClientRect().width})).filter(e=>e.left<0||e.right>${width}+1).slice(-25))`));assert(result.documentWidth<=width+1);assert(result.guide.x>=8&&result.guide.right<=width-8);assert(result.button.x>=8&&result.button.right<=width-8);
  await ev("document.querySelector('.customer-booking-guide').scrollIntoView({block:'start'})");
  const shot=await send('Page.captureScreenshot',{format:'png'});fs.writeFileSync(file.replace('.html','.png'),Buffer.from(shot.data,'base64'));
 }
 }finally{ws.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
