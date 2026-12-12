const $ = id => document.getElementById(id);
const form = $('settings-form');
let configuration = {}, presets = {}, current = {}, loading = false, lastError = '', noticeTimer;
const cancelling = new Set();
const numeric = new Set(['port','batch_frames','pipeline_batches','load_threads','process_threads','save_threads','tile_size','quality']);
const states = {external:'独立节点运行中',stopped:'已停止',starting:'启动中',running:'运行中',stopping:'停止中',error:'启动失败',queued:'排队中',completed:'等待取回',failed:'失败',cancelled:'已取消'};
function notice(text, error = false, persistent = false) { clearTimeout(noticeTimer); $('notice').hidden=false; $('notice').textContent=text; $('notice').className=error?'error':''; if(!persistent)noticeTimer=setTimeout(()=>$('notice').hidden=true,6000); }
async function api(path, method='GET', body) { const response=await fetch(`/api/${path}`,{method,headers:{'Content-Type':'application/json','X-Node-Control':'1'},body:body===undefined?undefined:JSON.stringify(body)}); const data=await response.json(); if(!response.ok)throw Error(typeof data.detail==='string'?data.detail:JSON.stringify(data.detail)); return data; }
function modelHint() { $('model-hint').textContent=$('model').value==='realesrgan-x4plus-anime'?'对比图第三列。线条更细，部分纹理会变平滑；固定先放大 4 倍，再缩到目标分辨率。比轻量模型更耗资源，建议从分块 256、GPU 线程 1 开始。':'轻量动画视频模型，支持 2、3、4 倍超分，适合兼顾速度和画质。'; }
function fill(settings) { configuration={...settings}; for(const element of form.elements) if(element.name in settings)element.value=settings[element.name]; detectPreset(); modelHint(); }
function detectPreset() { const entry=Object.entries(presets).find(([,values])=>Object.entries(values).every(([key,value])=>String(form.elements.namedItem(key).value)===String(value))); $('preset').value=entry?entry[0]:'custom'; }
function duration(seconds) { if(seconds===null||seconds===undefined)return '计算中'; if(seconds<60)return `${Math.round(seconds)} 秒`; if(seconds<3600)return `${Math.ceil(seconds/60)} 分钟`; return `${Math.floor(seconds/3600)} 小时 ${Math.ceil(seconds%3600/60)} 分`; }
async function copy(value) { try { await navigator.clipboard.writeText(value); notice('已复制'); } catch { notice('浏览器未允许复制，请手动选取内容。',true); } }
$('copy-address').onclick=()=>copy($('addresses').value);
$('copy-token').onclick=async()=>{try{const result=await api('token');await copy(result.token);}catch(e){notice(e.message,true);}};
$('preset').onchange=()=>{const values=presets[$('preset').value];if(values)for(const [name,value] of Object.entries(values))form.elements.namedItem(name).value=value;};
form.addEventListener('input',event=>{if(event.target.name)detectPreset();if(event.target.name==='model')modelHint();});
form.onsubmit=async event=>{event.preventDefault(); const data={...configuration};for(const element of form.elements)if(element.name)data[element.name]=numeric.has(element.name)?Number(element.value):element.value.trim();$('save').disabled=true;try{await api('settings','PUT',data);fill(data);notice('设置已保存，启动服务后生效。');}catch(e){notice(e.message,true);}finally{$('save').disabled=!!current.alive;}};
$('start').onclick=async()=>{ $('start').disabled=true;try{await api('start','POST');await refresh();}catch(e){notice(e.message,true);} };
$('stop').onclick=async()=>{if(current.tasks?.some(task=>task.state==='running')&&!confirm('停止服务后，当前视频将在下次启动时从头处理。确定停止？'))return;$('stop').disabled=true;try{await api('stop','POST');await refresh();}catch(e){notice(e.message,true);}};
$('close-log').onclick=()=>$('log-dialog').close();
function cell(row,text) { const td=document.createElement('td');td.textContent=text;row.append(td);return td; }
async function taskLog(id) { try { $('engine-log').textContent=(await api(`tasks/${id}/log`)).text;$('log-dialog').showModal(); } catch(e){notice(e.message,true);} }
async function cancelTask(id) {
  if(cancelling.has(id))return;
  cancelling.add(id);render(current);
  try { await api(`tasks/${id}/cancel`,'POST');notice('任务已取消，缓存已释放。'); }
  catch(e){notice(e.message,true);}
  finally{cancelling.delete(id);await refresh();}
}
function render(data) {
  current=data; $('state').textContent=states[data.state]||data.state;$('state').className=`badge ${data.state}`;
  $('start').disabled=data.alive;$('stop').disabled=!data.alive||data.state==='stopping'||data.external;
  $('external-note').hidden=!data.external;
  for(const element of form.elements)element.disabled=data.alive;
  $('save-hint').textContent=data.alive?'服务运行中。先停止服务，再调整设置。':'设置会保存到本机，下次启动继续使用。';
  const addresses=data.addresses||[];if(JSON.stringify(addresses)!==JSON.stringify([...$('addresses').options].map(o=>o.value))){const previous=$('addresses').value;$('addresses').replaceChildren(...addresses.map(value=>new Option(value,value)));if(addresses.includes(previous))$('addresses').value=previous;}
  $('readiness').textContent=data.engine.ready?`● ${data.engine.engine} · 已就绪`:data.engine.error;$('gpu').textContent=data.machine.gpu||'正在读取显卡信息…';
  $('disk').textContent=`缓存盘可用 ${(data.machine.free_gb||0).toFixed(1)} GB`;
  const visibleTasks=data.tasks.filter(task=>task.state!=='cancelled'||task.cleanup_pending);
  if(!data.task_cancel)notice('更新已安装，请重启服务控制台以启用任务取消。',false,true);
  $('task-count').textContent=visibleTasks.length;
  const active=data.tasks.find(t=>t.state==='running'),metrics=active?.metrics||{};
  $('phase').textContent=active?(metrics.stage||'正在处理'):(data.alive?'等待任务':'服务已停止');
  $('fps').textContent=metrics.fps?`${metrics.fps.toFixed(1)} fps`:'—';$('eta').textContent=active?duration(metrics.eta_seconds):'—';
  $('encoder').textContent=({h264_nvenc:'NVIDIA H.264',libx264:'CPU H.264'})[metrics.encoder]||'—';
  const body=$('tasks');body.replaceChildren();for(const task of visibleTasks){const row=document.createElement('tr');const title=cell(row,`${({anitrick:'Anitrack',windows:'Windows 客户端'})[task.client]||'来源未标记'} · ${task.id.slice(0,12)}`);if(task.name){const name=document.createElement('small');name.textContent=task.name;title.append(name);}cell(row,`${task.height}p`);const progress=cell(row,`${states[task.state]||task.state} · ${Math.round((task.progress||0)*100)}%`);const bar=document.createElement('progress');bar.max=1;bar.value=task.progress||0;bar.setAttribute('aria-label',`任务 ${task.id.slice(0,12)} 进度`);progress.append(bar);cell(row,[task.metrics?.model_name,task.error||task.message].filter(Boolean).join(' · '));const actions=cell(row,'');const button=document.createElement('button');button.textContent='日志';button.onclick=()=>taskLog(task.id);actions.append(button);const cancel=document.createElement('button');cancel.textContent=cancelling.has(task.id)?'取消中…':(task.cleanup_pending?'清理缓存':'取消任务');cancel.disabled=cancelling.has(task.id)||!data.task_cancel;cancel.onclick=()=>cancelTask(task.id);actions.append(cancel);body.append(row);}
  if(!visibleTasks.length){const row=document.createElement('tr');const td=cell(row,'暂无任务。可从 Anitrack 或 Windows 客户端提交。');td.colSpan=5;td.className='empty';body.append(row);}
  $('settings-summary').textContent=`${configuration.model==='realesrgan-x4plus-anime'?'Anime 6B':'AnimeVideo-v3'} · 每批 ${configuration.batch_frames||96} 帧 · ${configuration.pipeline_batches||3} 批流水线`;
  if(data.error&&data.error!==lastError){notice(data.error,true,true);lastError=data.error;}if(!data.error)lastError='';
}
async function refresh(){if(loading)return;loading=true;try{render(await api('status'));if($('logs-panel').open)$('logs').textContent=(await api('logs')).text||'暂无日志';}catch(e){$('state').textContent='连接已断开';$('state').className='badge error';$('start').disabled=true;$('stop').disabled=true;notice('服务连接已断开。请检查启动控制台是否仍在运行。',true,true);}finally{loading=false;}}
(async()=>{try{const data=await api('settings');presets=data.presets;fill(data.settings);await refresh();setInterval(refresh,1200);}catch(e){notice(e.message,true,true);}})();
