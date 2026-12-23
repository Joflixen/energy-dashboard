const el=id=>document.getElementById(id);
const fmt=v=>v==null?'—':Math.abs(v)>=1000?(v/1000).toFixed(2)+' kW':Math.round(v)+' W';
const magnitude=v=>v==null?null:Math.abs(v);
let chartHours=24,chartMode='detail',lastHistory=null,lastLive=null;
let dashboardScale=1;
const statisticIds=['stat-solar','stat-home','stat-import','stat-export','stat-battery-low','stat-battery-high'];
function clearStatistics(){for(const id of statisticIds)el(id).textContent='—'}
function renderSources(gateways){
    const items=gateways.map(g=>{const li=document.createElement('li');li.textContent=g.gateway_id+': '+fmt(g.solar_w);return li});
    if(!items.length){const li=document.createElement('li');li.textContent='No live source data available.';items.push(li)}
    el('sources').replaceChildren(...items);
}
function renderStatistics(points,solarValue){
    let solar=null,home=null,gridImport=null,gridExport=null,batteryLow=null,batteryHigh=null;
    const peak=(previous,value)=>previous==null?value:Math.max(previous,value);
    for(const b of points){
        const production=solarValue(b);
        if(typeof production==='number'&&Number.isFinite(production))solar=peak(solar,production);
        if(typeof b.load==='number'&&Number.isFinite(b.load))home=peak(home,b.load);
        if(typeof b.grid==='number'&&Number.isFinite(b.grid)){
            gridImport=peak(gridImport,Math.max(0,b.grid));gridExport=peak(gridExport,Math.max(0,-b.grid));
        }
        if(b.soc!=null){
            batteryLow=batteryLow==null?b.soc:Math.min(batteryLow,b.soc);
            batteryHigh=peak(batteryHigh,b.soc);
        }
    }
    for(const [id,value] of [['stat-solar',solar],['stat-home',home],['stat-import',gridImport],['stat-export',gridExport]])
        el(id).textContent=fmt(value);
    el('stat-battery-low').textContent=batteryLow==null?'—':batteryLow.toFixed(1)+'%';
    el('stat-battery-high').textContent=batteryHigh==null?'—':batteryHigh.toFixed(1)+'%';
}
function renderFlow(d){
    const labels={'solar-home':'Solar → Home','grid-home':'Grid → Home','battery-home':'Battery → Home',
        'solar-grid':'Solar → Grid','solar-battery':'Solar → Battery','grid-battery':'Grid → Battery','battery-grid':'Battery → Grid'};
    const valid=d?.flow_status==='estimated'&&Array.isArray(d.flow_routes)&&d.flow_routes.every(route=>labels[route]);
    const routes=valid?d.flow_routes:[];
    for(const line of document.querySelectorAll('.flow-route'))line.toggleAttribute('hidden',!routes.includes(line.dataset.route));
    let message;
    if(valid)
        message=routes.length?'Estimated routes: '+routes.map(route=>labels[route]).join(' · '):'No power flow detected.';
    else if(d?.flow_status==='unbalanced')message='Flow paths unavailable: power readings do not balance.';
    else message='Flow paths unavailable: complete power readings are needed.';
    if(el('flow-message').textContent!==message)el('flow-message').textContent=message;
}
function live(d){
    el('site').textContent=d.site+' · Live energy flow';
    el('solar').textContent=fmt(d.solar_w);el('load').textContent=fmt(d.load_w);el('grid').textContent=fmt(magnitude(d.grid_w));
    el('solar-state').textContent=d.solar_w==null?'Unknown':d.solar_w>0?'Producing':'Idle';
    el('load-state').textContent=d.load_w==null?'Unknown':d.load_w>0?'Consuming':'Idle';
    el('grid-state').textContent=d.grid_w==null?'Unknown':d.grid_w>0?'Importing':d.grid_w<0?'Exporting':'Idle';
    el('battery').hidden=!d.battery_present;
    renderFlow(d);
    if(d.battery_present){
        el('soc').textContent=d.battery_soc==null?'SOC unknown':d.battery_soc.toFixed(0)+'% SOC';
        el('batteryPower').textContent=fmt(magnitude(d.battery_w));
        el('battery-state').textContent=d.battery_w==null?'Unknown':d.battery_w>0?'Discharging':d.battery_w<0?'Charging':'Idle';
        el('runtime').textContent=d.battery_runtime_hours==null?'':'To reserve: '+d.battery_runtime_hours.toFixed(1)+' h';
    }
    renderSources(d.gateways);
    el('updated').textContent=d.gateways.length?'Updated '+new Date().toLocaleTimeString():'No samples yet';
}
function chart(history){
    const c=el('chart'),dpr=(devicePixelRatio||1)*dashboardScale,w=Math.max(280,c.clientWidth),h=Math.max(100,c.clientHeight);
    c.width=w*dpr;c.height=h*dpr;const ctx=c.getContext('2d');ctx.scale(dpr,dpr);
    const t1=Date.now(),duration=chartHours*3600000,t0=t1-duration,bins=new Map();
    const validSoc=v=>typeof v==='number'&&Number.isFinite(v)&&v>=0&&v<=100;
    const validPower=v=>typeof v==='number'&&Number.isFinite(v);
    const batterySource=history.battery_source??(lastLive?.gateways||[]).find(g=>g.battery_soc!=null||g.battery_w!=null)?.gateway_id;
    for(const s of history.samples){
        const t=new Date(s.timestamp).getTime();
        if(!Number.isFinite(t))continue;
        const interval=s.interval_seconds||300,key=t+':'+interval;
        const b=bins.get(key)||{time:t,interval,solar:0,seen:new Set(),load:null,grid:null,soc:null};
        if(validPower(s.solar_w)&&!b.seen.has(s.gateway_id)){b.solar+=s.solar_w;b.seen.add(s.gateway_id)}
        if(s.gateway_id===history.site_meter){b.load=s.load_w;b.grid=s.grid_w}
        if(batterySource!=null&&s.gateway_id===batterySource&&validSoc(s.battery_soc))b.soc=s.battery_soc;
        bins.set(key,b);
    }
    const points=[...bins.values()].sort((a,b)=>a.time-b.time);
    const recent=new Map((lastLive?.gateways||[]).filter(g=>{
        const age=t1-new Date(g.timestamp).getTime();return age>=0 && age<=15000;
    }).map(g=>[g.gateway_id,g]));
    const liveSoc=recent.get(batterySource)?.battery_soc;
    const hasSoc=points.some(b=>validSoc(b.soc))||validSoc(liveSoc);
    el('legend-battery').hidden=!hasSoc;
    const right=w-(hasSoc?45:15);
    const solarCurrent=history.solar_sources.length&&history.solar_sources.every(id=>recent.has(id)&&validPower(recent.get(id).solar_w))
        ?history.solar_sources.reduce((sum,id)=>sum+recent.get(id).solar_w,0):null;
    const site=recent.get(history.site_meter);
    const series=[
        {color:'#ffbb45',value:b=>history.solar_sources.length&&b.seen.size===history.solar_sources.length?b.solar:null,current:solarCurrent},
        {color:'#55bdf6',value:b=>b.load,current:site?.load_w},
        {color:'#b99bff',value:b=>b.grid,current:site?.grid_w}
    ];
    renderStatistics(points,series[0].value);
    let min=0,max=0;
    for(const s of series){
        for(const b of points){const v=s.value(b);if(validPower(v)){min=Math.min(min,v);max=Math.max(max,v)}}
        if(validPower(s.current)){min=Math.min(min,s.current);max=Math.max(max,s.current)}
    }
    if(min===max)max=1000;
    const decimals=Math.min(3,Math.max(1,Math.ceil(-Math.log10((max-min)/4000))));
    const x=t=>{
        const age=Math.max(0,Math.min(duration,t1-t));
        const fraction=chartMode==='detail'?1-Math.log1p(age/120000)/Math.log1p(duration/120000):1-age/duration;
        return 45+fraction*(right-45);
    },y=v=>20+(max-v)/(max-min)*(h-55);
    ctx.strokeStyle='#84919a';ctx.fillStyle='#f4f6f7';ctx.font='12px Arial';
    for(let i=0;i<5;i++){const v=max-(max-min)*i/4,yy=y(v);ctx.beginPath();ctx.moveTo(45,yy);ctx.lineTo(right,yy);ctx.stroke();ctx.fillText(Number((v/1000).toFixed(decimals)).toFixed(decimals)+'k',2,yy+4)}
    if(hasSoc){
        ctx.fillStyle='#86dc4b';
        for(let i=0;i<5;i++)ctx.fillText((100-i*25)+'%',right+6,20+i*(h-55)/4+4);
        ctx.fillStyle='#f4f6f7';
    }
    const axisLabel=(label,t)=>{const width=ctx.measureText(label).width;ctx.fillText(label,Math.max(45,Math.min(right-width,x(t)-width/2)),h-8)};
    if(chartMode==='detail'){
        const minutes=chartHours*60,ages=[...new Set([minutes,...[240,60,30,5].filter(n=>n<minutes),0])];
        for(const age of ages){
            const label=age===0?'Now':age>=1440 && age%1440===0?'-'+(age/1440)+'d':age>=60?'-'+(age/60)+'h':'-'+age+'m';
            axisLabel(label,t1-age*60000);
        }
    }else{
        for(let i=0;i<=4;i++){
            const t=t0+i*duration/4,date=new Date(t);
            const time=date.toLocaleTimeString([],{hour:'2-digit',minute:'2-digit',hour12:false});
            const label=chartHours>48?date.toLocaleDateString([],{month:'short',day:'numeric'}):chartHours>24?date.getDate()+' '+time:time;
            axisLabel(label,t);
        }
    }
    for(const s of series){
        ctx.strokeStyle=s.color;ctx.fillStyle=s.color;ctx.lineWidth=2;ctx.beginPath();let previous=null;
        for(const b of points){
            const v=s.value(b);
            if(!validPower(v)){previous=null;continue}
            if(previous==null || b.time-previous.time>Math.max(previous.interval,b.interval)*1000)ctx.moveTo(x(b.time),y(v));else ctx.lineTo(x(b.time),y(v));
            ctx.fillRect(x(b.time)-1,y(v)-1,3,3);previous=b;
        }
        if(validPower(s.current)){
            if(previous && t1-previous.time<=60000)ctx.lineTo(x(t1),y(s.current));else ctx.moveTo(x(t1),y(s.current));
            ctx.fillRect(x(t1)-2,y(s.current)-2,4,4);
        }
        ctx.stroke();
    }
    if(hasSoc){
        const ySoc=v=>20+(100-v)/100*(h-55);
        ctx.strokeStyle='#86dc4b';ctx.fillStyle='#86dc4b';ctx.lineWidth=2;ctx.beginPath();let previous=null;
        for(const b of points){
            if(!validSoc(b.soc)){previous=null;continue}
            if(previous==null || b.time-previous.time>Math.max(previous.interval,b.interval)*1000)ctx.moveTo(x(b.time),ySoc(b.soc));else ctx.lineTo(x(b.time),ySoc(b.soc));
            ctx.fillRect(x(b.time)-1,ySoc(b.soc)-1,3,3);previous=b;
        }
        if(validSoc(liveSoc)){
            if(previous && t1-previous.time<=60000)ctx.lineTo(x(t1),ySoc(liveSoc));else ctx.moveTo(x(t1),ySoc(liveSoc));
            ctx.fillRect(x(t1)-2,ySoc(liveSoc)-2,4,4);
        }
        ctx.stroke();
    }
}
async function getApi(path){const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),10000);try{let response;try{response=await fetch(path,{signal:controller.signal})}catch{throw Error(path+(controller.signal.aborted?': request timed out':': unable to reach the dashboard API'))}if(!response.ok)throw Error(path+': HTTP '+response.status);try{return await response.json()}catch{throw Error(path+(controller.signal.aborted?': request timed out':': invalid JSON response'))}}finally{clearTimeout(timer)}}
let liveUpdating=false,historyUpdating=false,historyPending=false,liveStatus='Connecting',liveErrors=[],historyError=null;
function renderNotices(){
    const errors=historyError?[...liveErrors,historyError]:liveErrors;
    el('status').textContent=liveStatus==='Disconnected'?'Disconnected':errors.length?'Warning':liveStatus;
    el('notices').hidden=!errors.length;
    el('notices').querySelector('strong').textContent='Dashboard needs attention';
    el('errors').replaceChildren(...errors.map(message=>{const li=document.createElement('li');li.textContent=message;return li}));
}
async function updateLive(){
    if(liveUpdating)return;liveUpdating=true;
    try{
        const d=await getApi('/api/live');
        if(!d || !Array.isArray(d.gateways) || !d.errors || typeof d.errors!=='object' || Array.isArray(d.errors))throw Error('/api/live: invalid response');
        const firstLive=!lastLive;
        live(d);lastLive=d;
        if(firstLive && lastHistory)chart(lastHistory);
        liveErrors=Object.entries(d.errors).map(([name,message])=>name+': '+message);
        liveStatus=d.gateways.length?'Live':'Waiting for gateway';
    }catch(error){
        lastLive=null;liveStatus='Disconnected';liveErrors=[error.message];
        for(const k of ['solar','load','grid'])el(k).textContent='—';
        el('battery').hidden=true;renderFlow(null);renderSources([]);el('updated').textContent='Live data unavailable';
        for(const name of ['solar','load','grid'])el(name+'-state').textContent='Unknown';
    }finally{liveUpdating=false;renderNotices()}
}
async function updateHistory(){
    if(historyUpdating){historyPending=true;return}
    historyUpdating=true;const requestedHours=chartHours;
    try{
        const data=await getApi('/api/history?hours='+requestedHours);
        if(requestedHours!==chartHours){historyPending=true;return}
        if(!data || !Array.isArray(data.samples) || !Array.isArray(data.solar_sources))throw Error('/api/history: invalid response');
        lastHistory=data;chart(data);historyError=null;
    }catch(error){
        if(requestedHours!==chartHours){historyPending=true;return}
        lastHistory=null;chart({samples:[],solar_sources:[],site_meter:null});historyError=error.message;
    }finally{
        historyUpdating=false;renderNotices();
        if(historyPending){historyPending=false;updateHistory()}
    }
}

let editing=null,configured=[];
el('settings-open').addEventListener('click',()=>{
    el('settings-dialog').showModal();el('settings-open').setAttribute('aria-expanded','true');
    loadGateways().catch(()=>{});loadChartSettings().then(changed=>{if(changed)updateHistory()});
});
el('settings-close').addEventListener('click',()=>el('settings-dialog').close());
el('settings-dialog').addEventListener('close',()=>{
    el('settings-open').setAttribute('aria-expanded','false');
    resetForm();el('setup-message').textContent='';
});
function resetForm(){
    editing=null;el('gateway-form').reset();el('gateway-id').readOnly=false;
    el('gateway-token').required=true;el('gateway-token').placeholder='';
    el('gateway-meter').checked=configured.length===0;
    el('gateway-save').textContent='Add controller';el('gateway-cancel').hidden=true;
}
async function setupRequest(path,options){
    let response;
    try{response=await fetch(path,options)}catch{throw Error('Unable to reach the dashboard API')}
    if(!response.ok){
        let detail='HTTP '+response.status;
        try{const body=await response.json();if(typeof body.detail==='string')detail=body.detail}catch{}
        throw Error(detail);
    }
    return response.status===204?null:response.json();
}
async function loadGateways(){
    try{
        const data=await setupRequest('/api/gateways');
        if(!Array.isArray(data.gateways))throw Error('Invalid gateway settings response');
        configured=data.gateways;
        el('gateway-list').replaceChildren(...configured.map(g=>{
            const li=document.createElement('li'),text=document.createElement('span');
            text.textContent=g.id+' — '+g.host+(g.site_meter?' (site meter)':'');
            const edit=document.createElement('button');edit.type='button';edit.textContent='Edit';edit.setAttribute('aria-label','Edit '+g.id);
            edit.addEventListener('click',()=>{
                editing=g.id;el('gateway-id').value=g.id;el('gateway-id').readOnly=true;
                el('gateway-host').value=g.host;el('gateway-type').value=g.type;
                el('gateway-meter').checked=g.site_meter;el('gateway-tls').checked=g.verify_tls;
                el('gateway-token').value='';el('gateway-token').required=false;el('gateway-token').placeholder='Leave blank to keep current key';
                el('gateway-save').textContent='Save changes';el('gateway-cancel').hidden=false;el('setup-message').textContent='';
                el('gateway-host').focus();
            });
            const remove=document.createElement('button');remove.type='button';remove.textContent='Remove';remove.setAttribute('aria-label','Remove '+g.id);
            remove.addEventListener('click',async()=>{
                if(!confirm('Remove controller '+g.id+'?'))return;
                remove.disabled=true;
                try{await setupRequest('/api/gateways/'+encodeURIComponent(g.id),{method:'DELETE'});await loadGateways();resetForm();el('setup-message').textContent='Controller removed.';updateLive();updateHistory();loadEnergy()}
                catch(error){el('setup-message').textContent='Unable to remove controller: '+error.message}
                finally{remove.disabled=false}
            });
            li.append(text,edit,remove);return li;
        }));
        if(!editing)el('gateway-meter').checked=configured.length===0;
    }catch(error){el('setup-message').textContent='Unable to load controller settings: '+error.message;throw error}
}
el('gateway-cancel').addEventListener('click',()=>{resetForm();el('setup-message').textContent=''});
el('gateway-form').addEventListener('submit',async event=>{
    event.preventDefault();const button=el('gateway-save');button.disabled=true;el('setup-message').textContent='Saving...';
    const data={id:el('gateway-id').value.trim(),host:el('gateway-host').value.trim(),token:el('gateway-token').value,
        type:el('gateway-type').value,site_meter:el('gateway-meter').checked,verify_tls:el('gateway-tls').checked};
    let saved=false;
    try{
        await setupRequest(editing?'/api/gateways/'+encodeURIComponent(editing):'/api/gateways',
            {method:editing?'PUT':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
        saved=true;el('gateway-token').value='';
        await loadGateways();resetForm();el('setup-message').textContent='Controller saved. Checking connection...';updateLive();updateHistory();loadEnergy();
    }catch(error){el('setup-message').textContent=(saved?'Controller saved, but settings could not be refreshed: ':'Unable to save controller: ')+error.message}
    finally{button.disabled=false}
});
function setChartRange(hours){
    if(chartHours!==hours){lastHistory=null;clearStatistics()}
    chartHours=hours;el('chart-range').value=String(hours);
    const label=hours===168?'7 days':hours===1?'1 hour':hours+' hours';
    el('chart-title').textContent='Last '+label;
    el('chart').setAttribute('aria-label','Power and battery charge over the last '+label);
    el('statistics-range').textContent='Last '+label+' · Based on recorded interval averages; missing data is excluded.';
}
async function loadChartSettings(){
    try{
        const settings=await getApi('/api/settings');
        if(![1,6,12,24,48,168].includes(settings.chart_range_hours))throw Error('Invalid chart range');
        const changed=chartHours!==settings.chart_range_hours;
        setChartRange(settings.chart_range_hours);
        el('chart-warning').hidden=true;
        return changed;
    }catch(error){
        el('chart-warning').textContent='Unable to load saved chart range; using '+chartHours+' hours: '+error.message;
        el('chart-warning').hidden=false;
        return false;
    }
}
el('chart-settings-form').addEventListener('submit',async event=>{
    event.preventDefault();
    const button=el('chart-settings-save');button.disabled=true;
    try{
        const settings=await setupRequest('/api/settings',{method:'PUT',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({chart_range_hours:Number(el('chart-range').value)})});
        setChartRange(settings.chart_range_hours);lastHistory=null;el('chart-warning').hidden=true;
        el('chart-settings-message').textContent='Chart range saved.';updateHistory();
    }catch(error){el('chart-settings-message').textContent='Unable to save chart range: '+error.message}
    finally{button.disabled=false}
});
for(const [id,mode] of [['chart-linear','linear'],['chart-detail','detail']]){
    el(id).addEventListener('click',()=>{
        chartMode=mode;el('chart-linear').setAttribute('aria-pressed',String(mode==='linear'));
        el('chart-detail').setAttribute('aria-pressed',String(mode==='detail'));
        if(lastHistory)chart(lastHistory);
    });
}
let energyRequest=0;
async function loadEnergy(){
    const request=++energyRequest,fields=['produced','consumed','imported','exported','stored'];
    try{
        const data=await getApi('/api/energy-summary');
        if(request!==energyRequest)return;
        if(!Array.isArray(data.errors))throw Error('Invalid energy response');
        for(const name of fields){
            const value=data[name==='stored'?'stored_wh_estimate':name+'_wh'];
            el('energy-'+name).textContent=typeof value==='number' && Number.isFinite(value)?(value/1000).toFixed(2)+' kWh':'—';
        }
        el('energy-message').textContent=data.errors.length?'Some energy totals are unavailable: '+data.errors.join('; '):'Totals refresh every five minutes. Stored energy is an estimate.';
    }catch(error){
        if(request!==energyRequest)return;
        for(const name of fields)el('energy-'+name).textContent='—';
        el('energy-message').textContent='Energy totals unavailable: '+error.message;
    }
}
function fitDashboard(){
    dashboardScale=Math.min(window.innerWidth/1200,window.innerHeight/900);
    document.documentElement.style.setProperty('--dashboard-scale',String(dashboardScale));
}
fitDashboard();
new ResizeObserver(()=>{if(lastHistory)chart(lastHistory)}).observe(el('chart'));
loadGateways().catch(()=>{});
loadChartSettings().finally(()=>updateHistory());
updateLive();
loadEnergy();
setInterval(updateLive,5000);
setInterval(updateHistory,60000);
setInterval(loadEnergy,300000);
window.addEventListener('resize',fitDashboard);
