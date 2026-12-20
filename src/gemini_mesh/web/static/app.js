"use strict";
const $ = id => document.getElementById(id);
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const enc = encodeURIComponent;
const states = {
  DELIVERED_TO_UI:["已送达控制台","green"],READY:["在线空闲","green"],ONLINE:["在线","green"],UNKNOWN:["待检测",""],
  DELIVERING:["投递中","blue"],SESSION_OFFLINE:["窗口未开","red"],INSTANCE_OFFLINE:["已离线","red"],
  AUTH_REQUIRED:["需要登录","red"],SESSION_UNRESPONSIVE:["页面无响应","red"],ERROR:["检测异常","red"],
  BUSY_GENERATING:["生成中","amber"],BUSY_INPUT_NOT_EMPTY:["输入框有草稿","amber"],BUSY_MCP_PENDING:["等待工具授权","amber"],
  QUEUED:["排队中","blue"],DEFERRED_BUSY:["忙碌排队","amber"],DEFERRED_OFFLINE:["离线等待","amber"],
  FAILED_RETRYABLE:["等待重试","red"],DEAD_LETTER:["死信","red"],NEEDS_MANUAL_REVIEW:["需人工核对","purple"],
  REPLIED:["已回复","green"],DELIVERED_TO_WEB:["已送达","green"]
};
const types = {task_assign:"任务分派",discussion:"讨论",review:"审查",deliverable:"最终交付",ack:"确认",escalation:"升级"};
const badge = (s, cls="tag") => '<span class="'+cls+' '+(states[s]?.[1]||"")+'">'+esc(states[s]?.[0]||s)+'</span>';
const btn = (action,id,text,cls="") => '<button type="button" class="'+cls+'" data-action="'+action+'" data-id="'+esc(id)+'">'+text+'</button>';
const options = (items,value) => items.map(([k,v])=>'<option value="'+esc(k)+'" '+(k===value?"selected":"")+'>'+esc(v)+'</option>').join("");
const time = t => new Date(t*1000).toLocaleString("zh-CN",{hour12:false});
let info, sessions=[], queue=false, offset=0, revision=0, timer, reloadTimer, openId="", connected=false;
const limit=30;
const nameOf = id => id==="PRODUCER"?"制作人":info.agents[id] ? info.agents[id].name+" ("+id+")" : id;
const members = () => Object.keys(info.agents).map(k=>[k,nameOf(k)]);
function toast(text){
  clearTimeout(timer);
  ($("dialog").open ? $("dialog") : document.body).append($("toast"));
  $("toast").textContent=text;
  timer=setTimeout(()=>$("toast").textContent="",5500);
}
async function api(path,method="GET",data){
  const res=await fetch("/api/"+path,{method,headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});
  const value=await res.json();
  if(!res.ok)throw Error(typeof value.detail==="string"?value.detail:"请检查输入字段");
  return value;
}
const post=(path,data)=>api(path,"POST",data);
async function run(fn,button){
  if(button?.disabled)return;
  if(button)button.disabled=true;
  try{await fn()}catch(e){toast(e.message)}
  finally{if(button)button.disabled=false}
}
function renderInfo(){
  const {paused,failed,agents,endpoints,counts:c}=info;
  $("engine").className="light "+(failed?"red":paused?"amber":"green");
  $("engine").textContent=failed?"引擎异常":paused?"已暂停":"运行中";
  $("pause").textContent=paused?"恢复投递":"暂停投递";
  $("stats").innerHTML=[["在线会话",c.online,"green"],["待投递",c.pending,""],["已投递",c.sent,""],["异常",c.errors,c.errors?"red":""]]
    .map(([k,v,color])=>'<span class="pill '+color+'">'+k+' <strong>'+v+'</strong></span>').join("");
  $("badge").textContent=c.errors||"";
  $("endpoints").innerHTML=Object.entries(endpoints).map(([k,e])=>
    '<div class="row line"><div class="grow"><strong>'+esc(e.label||k)+'</strong><br><small>端口 '+e.port+' · </small><span class="light '+(e.connected?"green":"")+'">'+(e.connected?"已连接":"未启动")+'</span></div>'+
    btn("endpoint",k,"编辑","text")+btn("launch",k,"打开浏览器")+'</div>').join("");
  $("size").textContent=Object.keys(agents).length;
  $("agents").innerHTML=Object.entries(agents).map(([k,a])=>{
    const ep=a.endpoint_id||a.resolved_endpoint, port=endpoints[ep]?.port;
    return '<div class="row"><div class="line"><span class="avatar">'+esc(k.slice(0,3))+'</span><div class="member"><h3>'+esc(nameOf(k))+'</h3><span class="role">'+esc(a.badge||a.role)+'</span></div>'+badge(a.status,"light")+
      '</div><div class="meta">'+esc(endpoints[ep]?.label||ep||"自动匹配")+(port?" : "+port:"")+'　·　'+esc(a.conversation_id.startsWith("REPLACE_WITH")?"待绑定":a.conversation_id)+'</div><div class="line actions">'+
      btn("prompt",k,"发送身份词","primary")+btn("edit",k,"编辑角色 / 绑定会话")+
      (["BUSY_INPUT_NOT_EMPTY","NEEDS_MANUAL_REVIEW"].includes(a.status)?btn("clearDraft",k,"清空草稿","danger"):"")+'</div></div>';
  }).join("")||'<div class="empty">添加成员后即可绑定会话</div>';
  $("task").innerHTML=options([["","全部任务"],...info.conversations.map(c=>[c,c])],$("task").value);
  $("who").innerHTML=options([["","全部角色"],["PRODUCER","制作人"],...members()],$("who").value);
}
let batches=new Map();
let retryId="";
function recovery(m, inQueue=false){
  if(!m.can_recover)return "";
  const id=m.message_id, review=m.status==="NEEDS_MANUAL_REVIEW";
  return '<div class="actions line recovery">'+
    (review?btn("submit_existing",id,"直接发送草稿","primary"):"")+
    btn("clear_and_resend",id,"清空并重发","danger")+btn("append_and_send",id,"无视草稿强发")+
    btn("mark-delivered",id,"标记已送达")+
    (inQueue&&(review||m.status==="DEAD_LETTER")?btn("requeue",id,"重新排队"):"")+'</div>';
}
function retryRail(recipients){
  if(queue)return "";
  const errors=recipients.filter(t=>t.can_recover);
  if(!errors.length)return "";
  return '<div class="retry-rail">'+errors.map(t=>{
    const name=nameOf(t.to_agent), reason=t.last_error||states[t.status]?.[0]||t.status;
    return '<button type="button" class="retry-trigger" data-action="retry" data-id="'+esc(t.message_id)+
      '" aria-expanded="'+(retryId===t.message_id)+'" title="'+esc(reason)+'" aria-label="'+esc(name+" · "+reason)+'">'+
      '<span class="bang">!</span>'+(recipients.length>1?'<span class="failed-name">'+esc(name)+'</span>':"")+'</button>';
  }).join("")+'</div>';
}
function retryPanel(recipients){
  const t=recipients.find(t=>t.can_recover&&t.message_id===retryId);
  if(!t||queue)return "";
  return '<div class="retry-panel"><strong>@'+esc(nameOf(t.to_agent))+'</strong> · '+
    esc(t.last_error||states[t.status]?.[0]||t.status)+recovery(t)+'</div>';
}
function card(m){
  const id=m.message_id, mine=m.from_agent==="PRODUCER", sender=info.agents[m.from_agent];
  const recipients=m.targets||[m];
  batches.set(id,recipients);
  const statusList=recipients.map(t=>'<span class="mention">@'+esc(nameOf(t.to_agent))+'</span>'+(mine?badge(t.status):"")).join("");
  const avatar=mine?"我":m.from_agent.slice(0,3);
  const role=mine?(m.producer_mode==="ask_reply"?"要求回复":"指示"):(sender?.badge||sender?.role||"成员");
  return '<article class="'+(mine?"mine":"other")+'" data-mid="'+esc(id)+'"><span class="face">'+esc(avatar)+'</span><div class="msg">'+
    '<div class="line by"><b>'+esc(nameOf(m.from_agent))+'</b><span class="role" title="'+esc(role)+'">'+esc(role)+'</span></div>'+
    '<div class="line recipients">'+statusList+'</div><div class="bubble-row"><div class="balloon">'+
    '<div class="line meta"><span>'+esc(m.conversation_id)+'</span>· '+esc(types[m.msg_type])+' · '+time(m.created_at)+(m.delivery_mode==="reference"?" · 引用":"")+'</div>'+
    '<div class="contents"><div class="preview">'+esc(m.preview)+'</div></div>'+
    '<div class="line foot"><button type="button" class="text expand">'+(m.truncated?"展开全文":"查看详情")+'</button><div class="grow"></div>'+(mine?"":badge(m.status))+'</div>'+
    (queue&&m.last_error?'<div class="danger">'+esc(m.last_error)+'</div>':"")+
    (queue?recovery(m,true):"")+'</div>'+retryRail(recipients)+'</div>'+retryPanel(recipients)+'</div></article>';
}
async function expand(el){
  const id=el.dataset.mid;
  const records=await Promise.all(batches.get(id).map(t=>api("messages/"+enc(t.message_id))));
  if(id!==openId)return;
  const m=records[0];
  el.classList.add("open");
  el.querySelector(".expand").textContent="收起";
  el.querySelector(".contents").innerHTML='<div class="full">'+esc(m.body)+'</div>'+
    (m.attachments||[]).map(p=>'<div class="meta">附件　'+esc(p)+'</div>').join("")+
    records.map(r=>'<div class="meta">@'+esc(nameOf(r.to_agent))+' · ID　'+esc(r.message_id)+'<br>回复　'+esc(r.reply_to||"无")+'</div>'+'<div class="timeline">'+r.events.map(e=>time(e.created_at)+"　"+esc(states[e.to_status]?.[0]||e.to_status)+"　"+esc(e.detail)).join("<br>")+'</div>').join("");
}
async function load(board=true){
  const token=++revision;
  const query=new URLSearchParams({conversation:$("task").value,agent:$("who").value,status:queue?"queue":$("status").value,offset,limit,grouped:!queue});
  const [snapshot,rows,dead]=await Promise.all([api("overview"),board?api("messages?"+query):null,board&&queue?api("deadletters"):[]]);
  if(token!==revision)return;
  info=snapshot;renderInfo();renderComposer();
  $("sync").textContent=(connected?"实时连接":"重新连接中")+" · "+new Date().toLocaleTimeString("zh-CN",{hour12:false});
  if(!rows)return;
  $("dead").innerHTML=dead.map(d=>'<div class="issue"><b>'+esc(d.name)+'</b><pre>'+esc(d.reason)+'</pre></div>').join("");
  const stream=$("stream"),top=stream.scrollTop,stick=follow;
  batches.clear();
  $("messages").innerHTML=(queue?rows:rows.reverse()).map(card).join("")||'<div class="empty"><strong>'+(queue?"没有待处理的消息":"暂无通信记录")+'</strong>'+(queue?"新异常会自动出现在这里":"选择下方成员，发出第一条指示")+'</div>';
  $("next").disabled=!offset;$("prev").disabled=rows.length<limit;
  $("page").textContent="第 "+(offset/limit+1)+" 页";
  $("page").parentElement.hidden=!offset&&rows.length<limit;
  if(retryId&&!rows.some(m=>(m.targets||[m]).some(t=>t.can_recover&&t.message_id===retryId)))retryId="";
  if(openId)for(const el of document.querySelectorAll("article"))if(el.dataset.mid===openId)await expand(el);
  stream.scrollTop=!queue&&stick&&!openId?stream.scrollHeight:top;checkScroll();
}
const input=(label,k,v="",attributes="")=>'<label>'+label+'<input required name="'+k+'" value="'+esc(v)+'" '+attributes+'></label>';
const select=(label,k,pairs,v)=>'<label>'+label+'<select name="'+k+'">'+options(pairs,v)+'</select></label>';
function modal(title,html,submit,save="保存"){
  $("heading").textContent=title;
  $("form").innerHTML=html+(submit?'<button class="primary" type="submit">'+save+'</button>':"");
  $("form").onsubmit=e=>{
    e.preventDefault();
    run(async()=>{
      const result=await submit(Object.fromEntries(new FormData($("form"))));
      $("dialog").close();toast(result||"已保存");await load();
    },e.submitter);
  };
  if(!$("dialog").open)$("dialog").showModal();
}
function endpoint(k=""){
  const e=info.endpoints[k]||{};
  modal(k?"编辑 Google 账号":"添加 Google 账号",input("账号备注","label",e.label||"",'placeholder="如 账户 2"')+
    '<details><summary>高级选项（端口与目录）</summary>'+
    '<label>端口<input type="number" name="port" min="1" max="65535" placeholder="自动分配可用端口" value="'+(e.port||"")+'" '+(k?"readonly":"")+'></label>'+
    '<label>浏览器数据目录<input name="profile_dir" placeholder="自动使用独立英文目录" value="'+esc(e.profile_dir)+'"></label></details>',async data=>{
      if(k)data.endpoint_id=k;
      if(!data.port)delete data.port;
      await post("endpoints",data);
    });
}
async function scan(){
  const r=await post("discover");sessions=r.sessions;
  return r;
}
const sessionLabel=s=>(info.endpoints[s.endpoint_id]?.label||s.endpoint_id)+" · "+(s.title||s.conversation_id);
async function edit(k=""){
  const a=info.agents[k]||{};
  const [defs,prompt]=await Promise.all([api("agents/defaults"),k?api("agents/"+enc(k)+"/prompt").then(v=>v.prompt):""]);
  let choices=[];
  const preset=k?a:defs.advisor;
  modal(k?"编辑成员与会话":"添加成员",
    '<label>已打开的会话<select name="pick"><option value="">正在发现会话…</option></select></label>'+
    input("或粘贴 Gemini 会话网址 / ID","conversation_id",a.conversation_id||"",'placeholder="https://gemini.google.com/app/…"')+
    (k?"":select("角色模板","template",[["advisor","研究顾问"],["brain","产品大脑"]],"advisor"))+
    '<small id="exampleMember"></small><details '+(k?"open":"")+'><summary>自定义 ID / 名称 / 定位</summary>'+
    input("成员 ID","agent_id",k||preset.agent_id,k?"readonly":"")+input("名称","name",preset.name)+input("定位","role",preset.role)+'</details>'+
    '<label class="draft-option"><input type="checkbox" name="allow_append_to_draft" '+(a.allow_append_to_draft?"checked":"")+'>自动投递时保留草稿并追加发送</label>'+
    '<small>开启后，已有文字和工具前缀会随新消息一起发送。默认关闭。</small>'+
    (k?btn("clearDraft",k,"清空草稿","danger"):"")+
    '<details><summary>专属身份词</summary><label>清空恢复默认模板<textarea name="prompt" placeholder="使用角色模板">'+esc(prompt)+'</textarea></label><small>{{agent_id}} · {{agent_name}} · {{agent_role}} · {{outbox_dir}} · {{roster_path}} · {{peers_summary}}</small></details>'+
    (k?btn("delete",k,"删除成员","danger"):""),async data=>{
      const picked=choices[data.pick];
      data.endpoint_id=picked?.endpoint_id||(data.conversation_id===a.conversation_id?a.endpoint_id:null)||null;
      data.allow_append_to_draft=data.allow_append_to_draft==="on";
      if(data.prompt===prompt)delete data.prompt;
      if(!k)for(const field of ["agent_id","name","role"])if(data[field]===defs[data.template][field])delete data[field];
      delete data.pick;
      const saved=await api(k?"agents/"+enc(k):"agents",k?"PUT":"POST",data);
      return saved.name+" ("+saved.agent_id+") 已保存";
    },"确认");
  const f=$("form").elements, pick=f.pick;
  function preview(){$("exampleMember").textContent=f.name.value+" ("+f.agent_id.value+") · "+f.role.value}
  preview();
  for(const field of ["name","agent_id","role"])f[field].oninput=preview;
  if(!k)f.template.onchange=()=>{
    for(const field of ["name","agent_id","role"])f[field].value=defs[f.template.value][field];
    preview();
  };
  pick.onchange=()=>{if(choices[pick.value])f.conversation_id.value=choices[pick.value].conversation_id};
  f.conversation_id.oninput=()=>{pick.value=""};
  const found=await scan();
  choices=found.sessions.filter(s=>!s.bound);
  pick.innerHTML=options([["",choices.length?"选择一个尚未绑定的会话":"没有空闲会话，可直接粘贴网址"],...choices.map((s,i)=>[String(i),sessionLabel(s)])],"");
}
async function quickJoin(i,template){
  const s=sessions[i];
  const a=await post("agents",{endpoint_id:s.endpoint_id,conversation_id:s.conversation_id,template});
  $("dialog").close();toast("已添加 "+a.name+" ("+a.agent_id+")");await load();
}
const selected=new Set();
let sending=false, follow=true;
function updateSend(){
  $("send").disabled=sending||!selected.size||!$("draft").value.trim();
}
function renderComposer(){
  for(const id of selected)if(!Object.hasOwn(info.agents,id))selected.delete(id);
  $("chips").innerHTML=members().map(([k,name])=>btn("mention",k,"@"+esc(name),selected.has(k)?"chosen":"")).join("")||"<small>添加成员后即可发送</small>";
  updateSend();
}
$("draft").oninput=updateSend;
$("draft").onkeydown=e=>{
  if(e.ctrlKey&&e.key==="Enter"&&!e.isComposing){e.preventDefault();if(!$("send").disabled)$("composer").requestSubmit()}
};
$("composer").onsubmit=async e=>{
  e.preventDefault();if($("send").disabled)return;
  sending=true;updateSend();
  const body=$("draft").value,conversation=$("task").value||undefined;
  try{
    await post("messages/send",{to:[...selected],body,conversation,producer_mode:$("noReport").checked?"directive":"ask_reply"});
    if($("draft").value===body)$("draft").value="";
    $("noReport").checked=true;offset=0;follow=true;
    $("status").value="";$("who").value="";
    toast("已写入发件箱");await load();
  }catch(err){toast(err.message)}
  finally{sending=false;updateSend()}
};
function checkScroll(){
  const el=$("stream");
  follow=el.scrollHeight-el.scrollTop-el.clientHeight<60;
  $("bottom").hidden=queue||(follow&&!offset);
}
$("stream").onscroll=checkScroll;
$("bottom").onclick=()=>{offset=0;follow=true;openId="";run(()=>load())};
async function tab(q){
  queue=q;offset=0;openId="";retryId="";follow=true;$("clear").hidden=!q;$("composer").hidden=q;$("stream").scrollTop=0;
  $("feed").classList.toggle("selected",!q);$("queue").classList.toggle("selected",q);
  $("status").hidden=q;
  await load();
}
async function prompts(k){
  const result=await post(k?"agents/"+enc(k)+"/send-prompt":"agents/send-all-prompts");
  toast(Object.entries(result).map(([id,msg])=>id+" · "+msg).join("\n")||"暂无角色");
}
const actions={
  launch:async k=>{await post("endpoints/"+enc(k)+"/launch");toast("已发出启动请求，请手动打开目标对话");setTimeout(()=>run(scan),2000)},
  endpoint,edit,prompt:prompts,
  retry:id=>{
    retryId=retryId===id?"":id;
    document.querySelectorAll(".retry-panel").forEach(p=>p.remove());
    for(const b of document.querySelectorAll(".retry-trigger")){
      const active=b.dataset.id===retryId;
      b.setAttribute("aria-expanded",String(active));
      if(active){
        const el=b.closest("article");
        el.querySelector(".msg").insertAdjacentHTML("beforeend",retryPanel(batches.get(el.dataset.mid)));
        el.querySelector(".retry-panel").scrollIntoView({block:"nearest"});
      }
    }
  },
  clearDraft:async k=>{
    if(!confirm("确认清空 "+nameOf(k)+" 输入框中的草稿？这不会点击发送。"))return;
    await post("agents/"+enc(k)+"/clear-draft");toast("草稿已清空");await load();
  },
  delete:async k=>{if(confirm("确定删除角色 "+k+"？")){await api("agents/"+enc(k),"DELETE");$("dialog").close();await load()}},
  mention:k=>{if(selected.has(k))selected.delete(k);else selected.add(k);renderComposer()},
  brain:i=>quickJoin(i,"brain"),advisor:i=>quickJoin(i,"advisor")
};
const forceLabels={
  submit_existing:"直接提交当前输入框的全部内容，不再写入消息。确认草稿对应这条消息？",
  clear_and_resend:"删除输入框中的草稿，重新写入并发送这条消息。确认继续？",
  append_and_send:"保留现有文字或工具，在末尾换行追加这条消息并一起发送。确认继续？"
};
for(const [mode,label] of Object.entries(forceLabels))actions[mode]=async id=>{
  if((queue||retryId!==id)&&!confirm(id+"\n"+label))return;
  try{
    await post("messages/"+enc(id)+"/force-send",{mode});
    toast("已确认提交");
  }finally{await load()}
};
for(const key of ["requeue","mark-delivered"])actions[key]=async id=>{
  if((queue||retryId!==id)&&!confirm(key==="requeue"?"已确认没有提交且草稿已处理？重新排队将再次投递。":"确认该消息已在网页提交？"))return;
  await post("messages/"+enc(id)+"/"+key);await load();
};
document.addEventListener("click",e=>{
  const b=e.target.closest("[data-action]");
  if(b){const fn=actions[b.dataset.action];if(fn)run(()=>fn(b.dataset.id),b);return}
  if(e.target.closest(".retry-panel,.retry-rail"))return;
  const el=e.target.closest("article");
  if(!el||window.getSelection().toString())return;
  follow=false;openId=openId===el.dataset.mid?"":el.dataset.mid;
  run(()=>load());
});
$("messages").onkeydown=e=>{if(e.key==="Enter"&&e.target.matches("article"))e.target.click()};
const click=(id,fn)=>$(id).onclick=()=>run(fn,$(id));
click("close",()=>$("dialog").close());
click("pause",async()=>{await post("engine/"+(info.paused?"resume":"pause"));await load()});
click("all",()=>prompts());
click("folder",()=>post("system/open-archive"));
click("refresh",async()=>{await post("agents/refresh-status");await load();toast("已检查会话状态")});
click("discover",async()=>{
  const r=await scan();
  modal("发现 "+sessions.length+" 个已开会话",sessions.map((s,i)=>'<div><strong>'+esc(sessionLabel(s))+'</strong><div class="line">'+
    (s.bound?'<small>已绑定 '+esc(nameOf(s.bound))+'</small>':btn("brain",i,"设为产品大脑")+btn("advisor",i,"加为研究顾问","primary"))+'</div></div>').join("")+
    (sessions.length?"":"<p>请先打开浏览器并手动打开已有的 Gemini 对话。</p>")+
    Object.keys(r.errors).map(k=>'<small>'+esc(info.endpoints[k]?.label||k)+' 未连接</small>').join(""));
});
click("newEndpoint",()=>endpoint());click("newAgent",()=>edit());
click("clear",async()=>{
  if(!confirm("确认删除格式错误文件和诊断、隐藏历史死信？待处理和需人工核对的消息会保留。"))return;
  const result=await post("deadletters/clear");offset=0;
  toast("已清理 "+result.cleared+" 条历史死信、"+result.files+" 个文件");await load();
});
click("feed",()=>tab(false));click("queue",()=>tab(true));
click("prev",()=>{offset+=limit;follow=true;return load()});
click("next",()=>{offset=Math.max(0,offset-limit);follow=true;return load()});
for(const id of ["who","task","status"])$(id).onchange=()=>{run(()=>tab(queue))};
const events=new EventSource("/api/events");
events.onopen=()=>{connected=true;run(()=>load())};
events.onerror=()=>{connected=false;$("sync").textContent="连接中断，正在重连…"};
let dirty=false;
for(const type of ["status_update","message_created","message_updated","engine_state","toast"]){
  events.addEventListener(type,e=>{
    if(type==="toast")toast(JSON.parse(e.data));
    if(type!=="status_update")dirty=true;
    clearTimeout(reloadTimer);
    reloadTimer=setTimeout(()=>{const board=dirty;dirty=false;run(()=>load(board))},100);
  });
}
run(()=>load());

click("settings",async()=>{
  const current=await api("settings");
  modal("设置 · 信封回复提示",
    '<label>投递信封末尾的提示<textarea name="reply_hint_template" required>'+esc(current.reply_hint_template)+'</textarea></label>'+
    '<small>{outbox_dir} 代表发件箱绝对路径，{message_id} 代表本条消息 ID。保存后从下一次投递生效。</small>'+
    '<div>'+btn("resetHint","","恢复默认","text")+'</div><div><strong>发送预览</strong><pre id="sample"></pre></div>',
    async data=>{await api("settings","PUT",data);return "回复提示已保存"},"保存设置");
  const box=$("form").elements.reply_hint_template;
  const preview=()=>{$("sample").textContent=box.value.replace(/{(outbox_dir|message_id)}/g,
    (_,key)=>key==="outbox_dir"?current.outbox_dir:"MSG-EXAMPLE-001")};
  box.oninput=preview;
  $("form").querySelector('[data-action="resetHint"]').onclick=()=>{box.value=current.default;preview()};
  preview();
});
