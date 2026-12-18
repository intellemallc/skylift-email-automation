"use strict";
const byId=id=>document.getElementById(id);
const initialRun = new URLSearchParams(location.search).get("run_id") || "";
let refreshing=false, chosenRequest="", loaded=false;
function populate(id, rows, valueKey, label, firstLabel) {
  const select=byId(id), previous=select.value;
  select.replaceChildren(new Option(firstLabel,""),...rows.map(row=>new Option(label(row),row[valueKey])));
  if([...select.options].some(option=>option.value===previous))select.value=previous;
}
function cell(row,text,className) {row.append(Desk.node("td",String(text),className));}
function inspectRequest(request) {
  chosenRequest=request.request_id;byId("request-detail").hidden=false;
  byId("request-image").hidden=!request.image_file;
  if(request.image_file) byId("request-image").src="/artifacts/captcha/youtube/"+encodeURIComponent(request.image_file);
  byId("request-context").textContent=`${request.model} · ${request.object||"Text request"} · ${Desk.time(request.duration_ms)} · ${request.status} · ${request.task_id||"manual review"}`;
  byId("request-prompt").textContent=request.prompt;
  byId("request-response").textContent=request.error || request.response || "(empty response)";
}
async function refresh() {
  if(refreshing)return;refreshing=true;
  try {
    const params=new URLSearchParams({run_id: loaded ? byId("run-filter").value : initialRun,task_id:byId("task-filter").value});
    const data=await Desk.api("/api/observability?"+params);
    const compareId=byId("compare-filter").value;
    const compare=compareId?await Desk.api("/api/observability?"+new URLSearchParams({run_id:compareId})):null;
    populate("run-filter",data.runs,"run_id",row=>`${row.run_id} · ${row.profile_id} · ${row.status}`,"All runs");
    if (!loaded && data.runs.some(run => run.run_id === initialRun)) byId("run-filter").value = initialRun;
    populate("compare-filter",data.runs,"run_id",row=>`${row.run_id} · ${row.profile_id}`,"No comparison");
    if(!loaded){
      const tasks=await Desk.api("/api/tasks");
      populate("task-filter",tasks,"task_id",row=>`${row.name||row.creator_id} · ${row.task_id}`,"All tasks");loaded=true;
    }
    const kind=byId("kind-filter").value;
    const rows=data.summary.filter(row=>row.kind===kind).sort((a,b)=>b.avg_ms-a.avg_ms);
    const baseline=new Map((compare?.summary||[]).map(row=>[`${row.kind}/${row.method}/${row.step}`,row]));
    const maximum=Math.max(1,...rows.map(row=>row.avg_ms));
    byId("latency-rows").replaceChildren();
    for(const item of rows){
      const tr=document.createElement("tr");cell(tr,`${item.method} / ${item.step}`);cell(tr,item.count,"num");
      const avg=Desk.node("td",Desk.time(item.avg_ms));const bar=Desk.node("div",undefined,"console-bar");const fill=document.createElement("span");fill.style.width=`${item.avg_ms/maximum*100}%`;bar.append(fill);avg.append(bar);tr.append(avg);
      cell(tr,Desk.time(item.p50_ms),"num");cell(tr,Desk.time(item.p95_ms),"num");cell(tr,Desk.time(item.last_ms),"num");
      const previous=baseline.get(`${item.kind}/${item.method}/${item.step}`);
      const difference=previous?item.avg_ms-previous.avg_ms:null;
      cell(tr,difference===null?"—":`${difference>=0?"+":"−"}${Desk.time(Math.abs(difference))}`,"num");
      byId("latency-rows").append(tr);
    }
    if(!rows.length){const tr=document.createElement("tr");const td=Desk.node("td","No recorded samples for this selection.");td.colSpan=7;tr.append(td);byId("latency-rows").append(tr);}
    const selected=data.runs.find(run=>run.run_id===byId("run-filter").value);
    byId("summary-metrics").replaceChildren(...[["Run",selected?.status||"All recorded runs"],["Timing samples",data.summary.reduce((n,row)=>n+row.count,0)],["Failed samples",data.summary.reduce((n,row)=>n+row.failed,0)],["Model records shown",data.model_requests.length]].map(([name,value])=>{
      const box=Desk.node("div",undefined,"console-metric");box.append(Desk.node("span",name),Desk.node("strong",String(value)));return box;
    }));
    byId("run-rows").replaceChildren();
    for(const run of data.runs){const tr=document.createElement("tr");const td=document.createElement("td");const button=Desk.node("button",run.run_id,"btn btn-quiet btn-small");button.addEventListener("click",()=>{byId("run-filter").value=run.run_id;refresh();});td.append(button);tr.append(td);for(const value of [run.profile_id,Desk.date(run.started_at),run.status,`${run.processed||0} / ${run.task_count}`,run.failed||0,run.duration_ms?Desk.time(run.duration_ms):"In progress / interrupted"])cell(tr,value);byId("run-rows").append(tr);}
    byId("event-list").replaceChildren(...data.events.slice().reverse().map(event=>{const row=Desk.node("div",undefined,`console-event ${event.level}`);const meta=Desk.node("div");meta.append(Desk.node("time",Desk.date(event.timestamp)),Desk.node("div",event.level,"console-context"));const body=Desk.node("div");body.append(Desk.node("p",event.message),Desk.node("div",[event.run_id,event.task_id,event.method,event.step].filter(Boolean).join(" · "),"console-context"));row.append(meta,body);return row;}));
    if(!data.events.length)byId("event-list").textContent="No recorded activity for this selection.";
    byId("request-list").replaceChildren(...data.model_requests.map(request=>{const button=Desk.node("button",`${Desk.date(request.timestamp)} · ${request.model} · ${request.object||"Text request"} · ${Desk.time(request.duration_ms)} · ${request.status}`,"btn btn-quiet");button.addEventListener("click",()=>inspectRequest(request));return button;}));
    const request=data.model_requests.find(row=>row.request_id===chosenRequest);if(request)inspectRequest(request);else byId("request-detail").hidden=true;
    Desk.status("page-status",`Updated ${new Date().toLocaleTimeString()} · ${rows.length} latency groups · UTC timestamps displayed in your local time.`);
  } catch(error) {Desk.status("page-status",error.message,true);}
  finally {refreshing=false;}
}
for(const id of ["run-filter","task-filter","compare-filter","kind-filter"])byId(id).addEventListener("change",refresh);
if (location.hash === "#events") byId("events-tab").click();
async function poll(){await refresh();setTimeout(poll,3000);}poll();
