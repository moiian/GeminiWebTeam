"use strict";
const $ = id => document.getElementById(id);
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const enc = encodeURIComponent;
const states = {
  READY:["在线空闲","green"],ONLINE:["在线","green"],UNKNOWN:["待检测",""],
  DELIVERING:["投递中","blue"],SESSION_OFFLINE:["窗口未开","red"],INSTANCE_OFFLINE:["已离线","red"],
  AUTH_REQUIRED:["需要登录","red"],SESSION_UNRESPONSIVE:["页面无响应","red"],ERROR:["检测异常","red"],
  BUSY_GENERATING:["生成中","amber"],BUSY_INPUT_NOT_EMPTY:["有草稿","amber"],BUSY_MCP_PENDING:["等待工具授权","amber"],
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
const nameOf = id => info.agents[id] ? info.agents[id].name+" ("+id+")" : id;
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
    '<div class="row line"><div class="grow"><strong>'+esc(k)+' · '+e.port+'</strong><br><span class="light '+(e.connected?"green":"")+'">'+(e.connected?"已连接":"未连接")+'</span></div>'+
    btn("endpoint",k,"编辑","text")+btn("launch",k,"启动 Chrome")+'</div>').join("");
  $("size").textContent=Object.keys(agents).length;
  $("agents").innerHTML=Object.entries(agents).map(([k,a])=>{
    const ep=a.endpoint_id||a.resolved_endpoint, port=endpoints[ep]?.port;
    return '<div class="row"><div class="line"><span class="avatar">'+esc(k.slice(0,3))+'</span><div class="member"><h3>'+esc(nameOf(k))+'</h3><span class="role">'+esc(a.badge||a.role)+'</span></div>'+badge(a.status,"light")+
      '</div><div class="meta">'+esc(ep||"自动匹配")+(port?" : "+port:"")+'　·　'+esc(a.conversation_id.startsWith("REPLACE_WITH")?"待绑定":a.conversation_id)+'</div><div class="line actions">'+
      btn("prompt",k,"发送身份词","primary")+btn("edit",k,"编辑角色 / 绑定会话")+'</div></div>';
  }).join("")||'<div class="empty">添加角色后即可绑定会话</div>';
  $("task").innerHTML=options([["","全部任务"],...info.conversations.map(c=>[c,c])],$("task").value);
  $("who").innerHTML=options([["","全部角色"],...members()],$("who").value);
}
function card(m){
  const id=m.message_id, manual=queue&&["DEAD_LETTER","NEEDS_MANUAL_REVIEW"].includes(m.status);
  return '<article tabindex="0" data-mid="'+esc(id)+'"><div class="line"><strong>'+esc(nameOf(m.from_agent))+'</strong><span class="arrow"> → </span><strong>'+esc(nameOf(m.to_agent))+'</strong><div class="grow"></div>'+badge(m.status)+'</div>'+
    '<div class="line meta"><span class="tag">'+esc(m.conversation_id)+'</span><span class="tag blue">'+esc(types[m.msg_type])+'</span>'+(m.delivery_mode==="inline"?"正文":"引用")+'<div class="grow"></div>'+time(m.created_at)+'</div>'+
    '<div class="contents"><div class="preview">'+esc(m.preview)+'</div></div>'+
    (queue&&m.last_error?'<div class="danger">'+esc(m.last_error)+'</div>':"")+
    (manual?'<div class="actions line">'+btn("mark-delivered",id,"标记已投递")+btn("requeue",id,"重新排队")+'</div>':"")+'</article>';
}
async function expand(el){
  const id=el.dataset.mid;
  const m=await api("messages/"+enc(id));
  if(id!==openId)return;
  el.classList.add("open");
  el.querySelector(".contents").innerHTML='<div class="full">'+esc(m.body)+'</div><div class="meta">消息 ID　'+esc(id)+'<br>回复　'+esc(m.reply_to||"无")+
    m.attachments.map(p=>'<br>附件　'+esc(p)).join("")+'</div><div class="timeline">'+m.events.map(e=>time(e.created_at)+"　"+esc(states[e.to_status]?.[0]||e.to_status)+"　"+esc(e.detail)).join("<br>")+'</div>';
}
async function load(board=true){
  const token=++revision;
  const query=new URLSearchParams({conversation:$("task").value,agent:$("who").value,status:queue?"queue":$("status").value,offset,limit});
  const [snapshot,rows,dead]=await Promise.all([api("overview"),board?api("messages?"+query):null,board&&queue?api("deadletters"):[]]);
  if(token!==revision)return;
  info=snapshot;renderInfo();
  $("sync").textContent=(connected?"实时连接":"重新连接中")+" · "+new Date().toLocaleTimeString("zh-CN",{hour12:false});
  if(!rows)return;
  $("dead").innerHTML=dead.map(d=>'<div class="issue"><b>'+esc(d.name)+'</b><pre>'+esc(d.reason)+'</pre></div>').join("");
  $("messages").innerHTML=rows.map(card).join("")||'<div class="empty"><strong>'+(queue?"没有待处理的消息":"暂无通信记录")+'</strong>'+(queue?"新异常会自动出现在这里":"使用快捷发信，或等待成员写入信箱")+'</div>';
  $("prev").disabled=!offset;$("next").disabled=rows.length<limit;
  $("page").textContent="第 "+(offset/limit+1)+" 页";
  $("page").parentElement.hidden=!offset&&rows.length<limit;
  if(openId)for(const el of document.querySelectorAll("article"))if(el.dataset.mid===openId)await expand(el);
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
  modal(k?"编辑 Chrome 实例":"新增账号端点",input("端点 ID","endpoint_id",k,k?"readonly":'placeholder="acct_3"')+
    input("本机端口","port",e.port||Math.max(9221,...Object.values(info.endpoints).map(x=>x.port))+1,'type="number" min="1" max="65535" '+(k?"readonly":""))+
    '<label>用户数据目录<input name="profile_dir" placeholder="留空按端点 ID 自动生成" value="'+esc(e.profile_dir)+'"></label>',async data=>{
      if(!k&&info.endpoints[data.endpoint_id])throw Error("端点 ID 已存在");
      await post("endpoints",data);
    });
}
async function scan(){
  const r=await post("discover");sessions=r.sessions;
  return r;
}
async function edit(k="",pick=null){
  const a=info.agents[k]||{};
  const prompt=k?(await api("agents/"+enc(k)+"/prompt")).prompt:"";
  const choices=()=>[["","手动输入或保留当前绑定"],...sessions.map((s,i)=>[String(i),s.endpoint_id+" · "+s.title+" · "+s.conversation_id])];
  modal(k?"编辑角色与会话":"添加 AI 角色",input("角色 ID","agent_id",k,k?"readonly":'placeholder="A2"')+
    input("名称","name",a.name)+input("定位","role",a.role)+select("已发现的会话","pick",choices(),pick===null?"":String(pick))+
    btn("rescan","","重新发现已开会话","text")+select("端点","endpoint_id",[["","跨端点自动匹配"],...Object.keys(info.endpoints).map(x=>[x,x])],a.endpoint_id)+
    input("会话 ID","conversation_id",a.conversation_id||"")+
    '<label>专属身份词 · 清空恢复默认模板<textarea name="prompt" placeholder="保存后使用默认模板">'+esc(prompt)+'</textarea></label><small>{{agent_id}} · {{agent_name}} · {{agent_role}} · {{outbox_dir}} · {{roster_path}} · {{peers_summary}}</small>'+
    (k?btn("delete",k,"删除角色","danger"):""),async data=>{
      data.endpoint_id=data.endpoint_id||null;
      if(k&&data.prompt===prompt)delete data.prompt;
      delete data.pick;
      await api(k?"agents/"+enc(k):"agents",k?"PUT":"POST",data);
    });
  const f=$("form").elements;
  f.pick.onchange=()=>{
    const s=sessions[f.pick.value];
    if(s){f.endpoint_id.value=s.endpoint_id;f.conversation_id.value=s.conversation_id}
  };
  if(pick!==null)f.pick.onchange();
  $("form").querySelector('[data-action="rescan"]').onclick=e=>run(async()=>{
    await scan();f.pick.innerHTML=options(choices(),"");toast("发现 "+sessions.length+" 个会话");
  },e.target);
}
function compose(){
  if(!members().length)return toast("请先添加 AI 角色");
  modal("快捷发信",select("发件人","from",members(),"Z")+select("收件人","to",members(),members().find(([k])=>k!=="Z")?.[0])+
    input("任务号","conversation",$("task").value,'placeholder="TASK-001"')+select("消息类型","type",Object.entries(types),"task_assign")+
    '<label>正文<textarea required name="body"></textarea></label>',async data=>{
      await post("messages/send",data);return "已写入发件箱";
    },"写入发件箱");
}
async function tab(q){
  queue=q;offset=0;openId="";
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
  delete:async k=>{if(confirm("确定删除角色 "+k+"？")){await api("agents/"+enc(k),"DELETE");$("dialog").close();await load()}},
  assign:async i=>edit($("form").elements["agent"+i].value,Number(i))
};
for(const key of ["requeue","mark-delivered"])actions[key]=async id=>{
  if(!confirm(key==="requeue"?"已确认没有提交且草稿已处理？重新排队将再次投递。":"确认该消息已在网页提交？"))return;
  await post("messages/"+enc(id)+"/"+key);await load();
};
document.addEventListener("click",e=>{
  const b=e.target.closest("[data-action]");
  if(b){const fn=actions[b.dataset.action];if(fn)run(()=>fn(b.dataset.id),b);return}
  const el=e.target.closest("article");
  if(!el||window.getSelection().toString())return;
  openId=openId===el.dataset.mid?"":el.dataset.mid;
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
  modal("发现 "+sessions.length+" 个已开会话",sessions.map((s,i)=>'<div><strong>'+esc(s.title)+'</strong><div class="meta">'+esc(s.endpoint_id+" · "+s.conversation_id)+'</div><div class="line">'+select("绑定到","agent"+i,[["","新角色"],...members()],"")+btn("assign",i,"选择会话","primary")+'</div></div>').join("")+
    (sessions.length?"":"<p>请先启动 Chrome 并手动打开已有的 Gemini 对话。</p>")+
    Object.keys(r.errors).map(k=>'<small>'+esc(k)+' 未连接</small>').join(""));
});
click("newEndpoint",()=>endpoint());click("newAgent",()=>edit());click("write",compose);
click("feed",()=>tab(false));click("queue",()=>tab(true));
click("prev",()=>{offset=Math.max(0,offset-limit);return load()});
click("next",()=>{offset+=limit;return load()});
for(const id of ["who","task","status"])$(id).onchange=()=>run(()=>tab(queue));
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
