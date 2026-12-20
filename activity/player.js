"use strict";
const $ = selector => document.querySelector(selector);
const demo = window.demoPlayer;
const deck = $("main"), slider = $("#progress"), drawer = $("dialog");
let sdk, session, state, start, dragging = false, busy = false, dead = false;
let order = 0, artKey, tab, toastTimer, searchTimer, searchId = 0;
const clock = secs => Math.floor(secs/60) + ":" + String(Math.floor(secs%60)).padStart(2,"0");
const element = (name, value) => {
  const node=document.createElement(name);
  if(value != null) node.textContent=value;
  return node;
};
function icon(button, name, label) {
  button.title=label;
  button.setAttribute("aria-label",label);
  if(button.firstChild && button.dataset.icon===name) return;
  button.dataset.icon=name;
  button.innerHTML='<svg aria-hidden="true"><use href="'+(demo?'':'icons.svg')+'#ico-'+name+'"></use></svg>';
}
document.querySelectorAll("[data-icon]").forEach(b=>icon(b,b.dataset.icon,b.title));
function toast(message, persistent=false) {
  clearTimeout(toastTimer);
  $("#toast").textContent=message;
  $("#toast").hidden=false;
  if(!persistent) toastTimer=setTimeout(()=>$("#toast").hidden=true,3100);
}
function failed(error) {
  dead=true;
  drawer.close();
  $("#retry").hidden=false;
  deck.classList.remove("playing");
  deck.querySelectorAll("button:not(#retry), #progress").forEach(b=>b.disabled=true);
  toast(error.message || "Не удалось подключиться к Discord.", true);
}
$("#retry").onclick=()=>location.reload();
async function request(action, data={}) {
  if(demo) return demo.request(action,data);
  const response=await fetch("/api/"+action, {
    method:"POST", headers:{"Content-Type":"application/json"},
    body:JSON.stringify({session,...data}),cache:"no-store",
    signal:AbortSignal.timeout(action==="spotify"||action==="add"?45000:14000)
  });
  if(action==="art" && response.ok) return URL.createObjectURL(await response.blob());
  const result=await response.json().catch(()=>({}));
  if(!response.ok) {
    const error=new Error(result.error||"Нет связи с плеером.");
    if(response.status===401 || action==="state" && response.status===409) failed(error);
    throw error;
  }
  return result;
}
async function art(s) {
  const key=s.seq+":"+s.hasArt;
  if(artKey===key) return;
  artKey=key;
  const old=document.querySelectorAll("#art img,#ambient img,#tint img");
  const remove=()=>old.forEach(n=>n?.remove());
  if(!s.hasArt) return remove();
  let src;
  try {
    src=await request("art",{seq:s.seq});
    if(!src) return remove();
    const image=new Image();
    image.alt="";
    image.src=src;
    await image.decode();
    if(artKey!==key) return;
    $("#art").append(image);
    $("#ambient").append(image.cloneNode());
    $("#tint").append(image.cloneNode());
    setTimeout(remove,680);
  } catch {
    if(artKey===key) remove();
  } finally {
    if(src?.startsWith("blob:")) setTimeout(()=>URL.revokeObjectURL(src),10000);
  }
}
function position() {
  const elapsed=state?.paused||state?.waiting||!state?.track ? 0 : (performance.now()-start)/1000;
  return (state?.position||0)+elapsed;
}
function timeline(value) {
  const duration=state?.track?.seconds||0;
  const time=duration ? Math.min(value,duration) : value;
  if(!dragging) slider.value=duration?time:0;
  slider.style.setProperty("--fill",duration?(time/duration*100)+"%":"0%");
  $("#elapsed").textContent=clock(time);
  slider.setAttribute("aria-valuetext",clock(time));
}
function frame() {
  if(state && !dead && !dragging && !document.hidden) timeline(position());
  requestAnimationFrame(frame);
}
function paint(s) {
  const changed=state?.seq!==s.seq;
  if(changed) dragging=false;
  state=s;
  start=performance.now();
  const t=s.track;
  const playing=!!t&&!s.paused&&!s.waiting;
  deck.classList.toggle("playing",playing);
  $("h1").textContent=t?.title || "Выбери музыку";
  $("#artist").textContent=t ? (s.waiting?"Ищу запись…":t.artist || "Без исполнителя") : "Нажми MUSIC";
  $("h1").title=$("h1").textContent;
  $("h1").style.fontSize=(t?.title?.length>20?2.82:t?.title?.length>=10?2.97:3.53)+"cqw";
  $("#end").textContent=t?.seconds?clock(t.seconds):"—";
  slider.max=t?.seconds||1;
  slider.disabled=!t?.seconds||s.waiting;
  if(!dragging) timeline(s.position);
  icon($("#pause"),playing?"pause-fill":"play-fill",playing?"Пауза":t?"Продолжить":"Открыть библиотеку");
  icon($("#like"),s.liked?"heart-fill":"heart",s.liked?"Убрать из любимых":"В любимые");
  $("#like").setAttribute("aria-pressed",s.liked);
  $("#like").disabled=!t||s.waiting;
  $("#pause").disabled=s.waiting;
  $("#shuffle").disabled=s.queue.length<2;
  $("#skip").disabled=!t;
  $("#previous").disabled=!t||s.waiting;
  $("#previous").title=s.hasPrevious?"Предыдущий трек":"С начала";
  $("#previous").setAttribute("aria-label",$("#previous").title);
  $("#repeat").disabled=!t;
  $("#repeat").setAttribute("aria-pressed",s.repeat!=="off");
  icon($("#repeat"),s.repeat==="one"?"repeat-once":"repeat",({off:"Зациклить трек",one:"Зациклить очередь",all:"Отключить цикл"})[s.repeat]);
  if(drawer.open && tab==="upcoming") queue();
  art(s);
}
async function sync() {
  if(dead||busy||dragging) return;
  const stamp=++order;
  try {
    const s=await request("state");
    if(stamp===order&&!dragging&&!dead) paint(s);
  } catch(e) {
    if(!dead) toast("Восстанавливаю связь…");
  }
}
async function action(name, data={}) {
  if(dead||busy||!state) return;
  busy=true;
  ++order;
  const seq=state.seq;
  try {
    if(name==="add"||name==="spotify") toast("Добавляю в очередь…",true);
    paint(await request(name,{seq,...data}));
    if(name==="shuffle") {
      $("#shuffle").classList.add("pulse");
      setTimeout(()=>$("#shuffle").classList.remove("pulse"),500);
      toast("Очередь перемешана");
    }
    if(name==="repeat") toast(({off:"Цикл выключен",one:"По кругу · трек",all:"По кругу · очередь"})[state.repeat]);
    if(name==="add"||name==="spotify") {
      $("#query").value="";
      drawer.close();
      toast("Добавлено в очередь");
    }
  } catch(e) {
    if(!dead) toast(e.message);
  } finally { busy=false; }
}
for(const name of ["previous","skip","like","repeat","shuffle","pause"]) {
  $("#"+name).onclick=()=>name==="pause"&&!state?.track?openTab("library"):action(name);
}
slider.oninput=()=>{ dragging=true; timeline(+slider.value); };
slider.onchange=async()=>{
  if(!dragging) return;
  const seconds=Math.min(Math.floor(+slider.value),state.track.seconds-1);
  dragging=false;
  await action("seek",{seconds});
};
slider.onpointercancel=()=>{dragging=false;};
slider.onblur=()=>{dragging=false;};
function songs(rows,library=false) {
  const area=$("#songs");
  const content=JSON.stringify([library,rows]);
  if(area._previous===content) return;
  area._previous=content;
  area.replaceChildren();
  if(!rows.length) area.append(element("p",library?"Ничего не найдено. Добавь треки через /telegram или вставь ссылку Spotify.":"Дальше пока пусто. Выбери трек в библиотеке."));
  rows.forEach((song,i)=>{
    const row=element(library?"button":"div");
    row.className="song";
    const text=element("div");
    text.append(element("b",song.title),element("small",song.artist));
    row.append(element("span",library?"+":String(i+1).padStart(2,"0")),text,element("span",song.seconds?clock(song.seconds):"—"));
    if(library) row.onclick=()=>action("add",{id:song.id});
    area.append(row);
  });
}
function queue() {
  const rows=state?.queue||[];
  $("#queueCount").textContent="Дальше · "+rows.length;
  songs(rows);
}
async function search() {
  const query=$("#query").value.trim();
  const serial=++searchId;
  if(/^(https?:|spotify:)/i.test(query)) {
    if(demo) return toast("Ссылки Spotify работают в Discord");
    return action("spotify",{url:query});
  }
  try {
    const rows=await request("library",{query});
    if(tab==="library" && serial===searchId) songs(rows,true);
  } catch(e) { if(!dead) toast(e.message); }
}
function openTab(next) {
  if(!state||dead) return;
  $("#toast").hidden=true;
  tab=next;
  if(!drawer.open) drawer.show();
  $("#deck").inert=true;

  $("#upcoming").setAttribute("aria-pressed",tab==="upcoming");
  $("#library").setAttribute("aria-pressed",tab==="library");
  $("form").hidden=tab!=="library";
  $("#queueTools").hidden=tab==="library";
  $("#songs").scrollTop=0;
  clearTimeout(searchTimer);
  if(tab==="upcoming") queue();
  else {
    $("#query").value="";
    $("#songs").replaceChildren();
    $("#songs")._previous=null;
    search();
  }
}
drawer.onclose=()=>{
  $("#deck").inert=false;

  clearTimeout(searchTimer);
  $("#open").focus();
};
$("#music").onclick=()=>openTab("library");
$("#open").onclick=()=>openTab(state?.track?"upcoming":"library");
$("#upcoming").onclick=()=>openTab("upcoming");
$("#library").onclick=()=>openTab("library");
$("#close").onclick=()=>drawer.close();
document.onkeydown=e=>{ if(e.key==="Escape") drawer.close(); };
$("form").onsubmit=e=>{e.preventDefault();clearTimeout(searchTimer);search();};
$("#query").oninput=()=>{
  clearTimeout(searchTimer);
  ++searchId;
  if(!/^(https?:|spotify:)/i.test($("#query").value.trim())) searchTimer=setTimeout(search,260);
};
async function startPlayer() {
  if(!demo) {
    if(window.parent===window) throw Error("Открой /activity в чате голосового канала Discord.");
    const config=await (await fetch("/config")).json();
    sdk=new window.DiscordSDK(config.client);
    await Promise.race([sdk.ready(),new Promise((_,reject)=>setTimeout(()=>reject(Error("Discord не ответил.")),15000))]);
    if(sdk.guildId!==config.guild||!sdk.channelId) throw Error("Открой плеер на сервере бота.");
    const {code}=await sdk.commands.authorize({client_id:config.client,response_type:"code",state:"",prompt:"none",scope:["identify"]});
    const result=await request("login",{code,guild:sdk.guildId,channel:sdk.channelId});
    await sdk.commands.authenticate({access_token:result.access_token});
    session=result.session;
  }
  paint(await request("state"));
  frame();
  const poll=async()=>{
    if(!document.hidden) await sync();
    if(!dead) setTimeout(poll,1300);
  };
  setTimeout(poll,1300);
  document.onvisibilitychange=()=>{if(!document.hidden) sync();};
}
startPlayer().catch(failed);
