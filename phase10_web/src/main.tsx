import React, { useState } from "react";
import { createRoot } from "react-dom/client";
import { Alert, Button, Card, Checkbox, ConfigProvider, Form, Input, Select, Space, Table, Tag, Typography, theme } from "antd";
import "antd/dist/reset.css";
import "./style.css";

const {Title,Text} = Typography;
type Scope = {kind:string;scope_id:number};
type CardData = {
  snapshot_id:number|null; code:string; label:string; version:number;
  revision:number|null; unit:string; status:string; value:string|null;
  source:string; computed_at:string|null; stale:boolean;
  publication:string|null; formula:string; date_basis:string;
  period:{start:string;end_exclusive:string}; scope:{kind:string;id:number};
};
type Agent = {code:string;label:string;enabled:boolean;tools:string[];version:number};
type AgentResult = {run_id:number;mode:string;verified_erp_data:CardData[];interpretation:string};
type WindowData = Scope & {start:string;end:string;published:boolean};
type Credentials = {tenant:string;username:string;password:string};

const rootPath="/api/v1/intelligence/";
const today = new Date(Date.now()+5*60*60*1000).toISOString().slice(0,10);
const begin=today.slice(0,8)+"01";
const scopeValue=(s:Scope)=>s.kind+":"+s.scope_id;

class SessionExpired extends Error {}

async function requireSuccess(response:Response,hasSession:boolean):Promise<void> {
  if(response.ok)return;
  if(response.status===401||response.status===403){
    const body=await response.json().catch(()=>null);
    if(hasSession&&(response.status===401||body?.detail==="Invalid or expired token")){
      throw new SessionExpired("Session expired or login failed. Sign in again.");
    }
    throw new Error(response.status===401?"Session expired or login failed. Sign in again.":
      "This action or scope is not permitted.");
  }
  throw new Error(response.status===409?"Source or revision conflict; check the backend.":
    `Request failed (${response.status}). Check the API input.`);
}

async function request<T>(path:string,token:string,options:RequestInit={}):Promise<T>{
  const headers=new Headers(options.headers);
  headers.set("Accept","application/json");
  if(options.body) headers.set("Content-Type","application/json");
  if(token) headers.set("Authorization","Bearer "+token);
  const r=await fetch(path,{...options,headers,cache:"no-store",credentials:"same-origin"});
  await requireSuccess(r,Boolean(token));
  return r.json() as Promise<T>;
}

function query(w:WindowData):string {
  return new URLSearchParams({kind:w.kind,scope_id:String(w.scope_id),start:w.start,
                              end:w.end,published:String(w.published)}).toString();
}
function value(c:CardData):string{
  if(c.value===null)return c.status==="suppressed"?"Suppressed":"No data";
  return c.value+" "+c.unit;
}
function state(c:CardData){
  if(c.status!=="ready")return <Tag color="default">{c.status.replaceAll("_"," ")}</Tag>;
  return <Tag color={c.stale?"orange":"cyan"}>{c.stale?"Stale":"Ready"}</Tag>;
}

function App(){
  const [token,setToken]=useState("");
  const [scopes,setScopes]=useState<Scope[]>([]);
  const [chosen,setChosen]=useState<string>();
  const [start,setStart]=useState(begin);
  const [end,setEnd]=useState(today===begin?new Date(Date.now()+86400000+5*3600000).toISOString().slice(0,10):today);
  const [published,setPublished]=useState(false);
  const [cards,setCards]=useState<CardData[]>([]);
  const [loaded,setLoaded]=useState(false);
  const [agents,setAgents]=useState<Agent[]>([]);
  const [selected,setSelected]=useState<string>();
  const [metrics,setMetrics]=useState<string[]>([]);
  const [language,setLanguage]=useState("en");
  const [answer,setAnswer]=useState<AgentResult>();
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const scope=scopes.find(s=>scopeValue(s)===chosen);
  function clear(){
    setCards([]);setLoaded(false);setAgents([]);setSelected(undefined);setMetrics([]);setAnswer(undefined);setError("");
  }
  function windowData():WindowData{
    if(!scope||!start||!end||start>=end)throw new Error("Select a valid scope and date range (end exclusive).");
    return {...scope,start,end,published};
  }
  async function perform(fn:()=>Promise<void>){
    setBusy(true);setError("");
    try{await fn();}catch(e){
      if(e instanceof SessionExpired){setToken("");setScopes([]);setChosen(undefined);clear();}
      setError(e instanceof Error?e.message:"Request failed.");
    }finally{setBusy(false);}
  }
  async function login(v:Credentials){
    await perform(async()=>{
      const login=await request<{access_token:string}>("/api/v1/auth/login/","",{method:"POST",body:JSON.stringify(v)});
      const options=await request<Scope[]>(rootPath+"scopes/",login.access_token);
      clear();setScopes(options);setChosen(options[0]?scopeValue(options[0]):undefined);setToken(login.access_token);
    });
  }
  async function logout(){
    // Immediately discard credentials and displayed data. No local/session storage.
    const old=token;setToken("");setScopes([]);setChosen(undefined);clear();
    try{await request("/api/v1/auth/logout/",old,{method:"POST"});}catch{/* Server token expiry remains active. */}
  }
  async function load(){
    await perform(async()=>{
      const w=windowData();
      setAnswer(undefined);
      const [data,list]=await Promise.all([
        request<{metrics:CardData[]}>(rootPath+"dashboard/?"+query(w),token),
        request<Agent[]>(rootPath+"agents/?"+new URLSearchParams({kind:w.kind,scope_id:String(w.scope_id)}),token),
      ]);
      setCards(data.metrics);setAgents(list);setLoaded(true);setSelected(undefined);setMetrics([]);
    });
  }
  async function refresh(code:string){
    await perform(async()=>{
      const w=windowData();
      await request(rootPath+"snapshots/refresh/",token,{method:"POST",body:JSON.stringify({
        kind:w.kind,scope_id:w.scope_id,start:w.start,end:w.end,code,key:crypto.randomUUID()
      })});
      const data=await request<{metrics:CardData[]}>(rootPath+"dashboard/?"+query(w),token);
      setCards(data.metrics);setAnswer(undefined);
    });
  }
  async function run(){
    await perform(async()=>{
      const w=windowData();
      if(!selected||!metrics.length)throw new Error("Select an agent and at least one metric.");
      const result=await request<AgentResult>(rootPath+"agents/run/",token,{method:"POST",body:JSON.stringify({
        ...w,agent:selected,metrics,language,key:crypto.randomUUID()
      })});
      setAnswer(result);
    });
  }
  async function exportCsv(){
    await perform(async()=>{
      const w=windowData();
      const r=await fetch(rootPath+"export/?"+query(w),{headers:{Authorization:"Bearer "+token},cache:"no-store"});
      await requireSuccess(r,Boolean(token));
      const url=URL.createObjectURL(await r.blob());
      const a=document.createElement("a");a.href=url;a.download="tradeeye-kpi.csv";a.click();
      setTimeout(()=>URL.revokeObjectURL(url),1000);
    });
  }
  const activeAgent=agents.find(a=>a.code===selected);
  const columns=[
    {title:"KPI",key:"label",render:(_:unknown,c:CardData)=><div><Text strong>{c.label}</Text><br/><Text type="secondary" className="small">{c.date_basis}</Text></div>},
    {title:"Value",key:"value",render:(_:unknown,c:CardData)=><Text className="number" strong>{value(c)}</Text>},
    {title:"Freshness",key:"status",render:(_:unknown,c:CardData)=><>{state(c)}<br/><Text className="small" type="secondary">{c.computed_at?new Date(c.computed_at).toLocaleString("en-PK",{timeZone:"Asia/Karachi"}):"Not computed"}</Text></>},
    {title:"Version / revision",key:"revision",render:(_:unknown,c:CardData)=><>{c.version} / {c.revision??"—"}<br/><Text type="secondary" className="small">{c.publication??"—"}</Text></>},
    {title:"Source",key:"source",render:(_:unknown,c:CardData)=><Text className="small">{c.source}</Text>},
    {title:"",key:"action",render:(_:unknown,c:CardData)=><Button size="small" disabled={busy||published} onClick={()=>void refresh(c.code)}>Refresh</Button>}
  ];
  return <ConfigProvider theme={{algorithm:theme.darkAlgorithm,token:{colorPrimary:"#26cfab",colorBgBase:"#10171f",borderRadius:8,fontFamily:"Inter, system-ui, Segoe UI, sans-serif"}}}>
    <main className="shell">
      <header><div><Text strong className="brand">TRADEEYE</Text><Title level={2}>Executive Intelligence</Title></div>{token&&<Button disabled={busy} onClick={()=>void logout()}>Sign out</Button>}</header>
      {!token?<Card className="login" title="Sign in to your tenant">
        {error&&<Alert type="error" message={error} showIcon/>}
        <Form layout="vertical" onFinish={login} disabled={busy} requiredMark={false}>
          <Form.Item label="Tenant slug" name="tenant" rules={[{required:true}]}><Input autoComplete="organization"/></Form.Item>
          <Form.Item label="Username" name="username" rules={[{required:true}]}><Input autoComplete="username"/></Form.Item>
          <Form.Item label="Password" name="password" rules={[{required:true}]}><Input.Password autoComplete="current-password"/></Form.Item>
          <Button type="primary" htmlType="submit" block loading={busy}>Sign in</Button>
        </Form>
      </Card>:<>
        {error&&<Alert type="error" message={error} showIcon closable onClose={()=>setError("")}/>}
        <Card className="filters">
          <div className="filter-grid">
            <div><label>Authorized scope</label><Select style={{width:"100%"}} disabled={busy} value={chosen}
              options={scopes.map(s=>({value:scopeValue(s),label:`${s.kind} · ${s.scope_id}`}))}
              onChange={v=>{setChosen(v);clear();}} /></div>
            <div><label>Period start</label><Input type="date" disabled={busy} value={start} onChange={e=>{setStart(e.target.value);clear();}}/></div>
            <div><label>End (exclusive)</label><Input type="date" disabled={busy} value={end} onChange={e=>{setEnd(e.target.value);clear();}}/></div>
          </div>
          <Space wrap className="actions">
            <Checkbox disabled={busy} checked={published} onChange={e=>{setPublished(e.target.checked);clear();}}>Published only</Checkbox>
            <Button type="primary" disabled={!scope} loading={busy} onClick={()=>void load()}>Load dashboard</Button>
            <Button disabled={!loaded||busy} onClick={()=>void exportCsv()}>Export CSV</Button>
          </Space>
          {!scopes.length&&<Alert className="notice" message="No exact-scope grants. Ask your ERP administrator." type="info"/>}
        </Card>
        {loaded&&<>
          <div className="summary">
            {cards.filter(c=>c.status==="ready").slice(0,4).map(c=><Card key={c.code} size="small">
              <Text type="secondary">{c.label}</Text><div className="metric">{value(c)}</div>{state(c)}
            </Card>)}
          </div>
          <Card title="Governed KPI snapshots">
            <Table rowKey="code" size="middle" columns={columns} dataSource={cards} pagination={{pageSize:10}}
              scroll={{x:900}} locale={{emptyText:"No permitted metrics for this exact scope."}}/>
          </Card>
          <Card title="Role-based agent">
            <div className="agent-grid">
              <div><label>Agent</label><Select style={{width:"100%"}} value={selected} disabled={busy}
                options={agents.map(a=>({label:a.label,value:a.code,disabled:!a.enabled}))}
                onChange={x=>{setSelected(x);setMetrics([]);setAnswer(undefined);}}/></div>
              <div><label>Metrics (maximum 8)</label><Select mode="multiple" style={{width:"100%"}} value={metrics}
                disabled={busy||!activeAgent} maxCount={8} options={(activeAgent?.tools??[]).map(x=>({value:x,label:cards.find(c=>c.code===x)?.label??x}))}
                onChange={x=>{setMetrics(x);setAnswer(undefined);}}/></div>
              <div><label>Language</label><Select style={{width:"100%"}} value={language} disabled={busy}
                options={[{value:"en",label:"English"},{value:"ur",label:"Roman Urdu"}]} onChange={setLanguage}/></div>
            </div>
            <Button className="actions" type="primary" disabled={busy||!metrics.length} onClick={()=>void run()}>Run read-only agent</Button>
            {answer&&<section className="answer">
              <Title level={5}>Verified ERP data</Title>
              <Table rowKey="code" size="small" dataSource={answer.verified_erp_data} pagination={false} columns={columns.slice(0,5)} scroll={{x:750}}/>
              <Title level={5} className="actions">Interpretation ({answer.mode})</Title><Text>{answer.interpretation}</Text>
            </section>}
          </Card>
        </>}
      </>}
    </main>
  </ConfigProvider>;
}
createRoot(document.getElementById("root")!).render(<App/>);
