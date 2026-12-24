const el=id=>document.getElementById(id);
const fmt=v=>v==null?'—':Math.abs(v)>=1000?(v/1000).toFixed(2)+' kW':
    v!==0&&Math.abs(v)<1?Number(v.toPrecision(3))+' W':Math.round(v)+' W';
let chartHours=24,chartMode='detail',lastHistory=null,lastLive=null;
let dashboardScale=1;
const chartHasSoc={detail:false,daily:false};
const statisticIds=['stat-solar','stat-home','stat-import','stat-export','stat-battery-low','stat-battery-high'];
function clearStatistics(){for(const id of statisticIds)el(id).textContent='—'}
function renderSources(gateways){
    const items=gateways.map(g=>{const li=document.createElement('li');li.textContent=g.gateway_id+': '+fmt(g.solar_w);return li});
    if(!items.length){const li=document.createElement('li');li.textContent='No live source data available.';items.push(li)}
    el('sources').replaceChildren(...items);
}
function renderPhaseSummary(data){
    const phases=data?.phase_load_w,peaks=data?.phase_peak_w;
    const names=phases&&typeof phases==='object'&&!Array.isArray(phases)?Object.keys(phases).sort():[];
    const items=names.filter(name=>['A','B','C'].includes(name)).map(name=>{
        const row=document.createElement('tr');
        const power=value=>Number.isFinite(value)&&value>=0?fmt(value):'—';
        for(const value of [name,power(phases[name]),power(peaks?.[name])]){
            const cell=document.createElement('td');cell.textContent=value;row.append(cell);
        }
        return row;
    });
    if(!items.length){
        const row=document.createElement('tr'),cell=document.createElement('td');
        cell.colSpan=3;cell.textContent='Phase loads unavailable.';row.append(cell);items.push(row);
    }
    el('phase-summary').replaceChildren(...items);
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
    const knownRoutes=['solar-home','grid-home','battery-home','solar-grid','solar-battery','grid-battery','battery-grid'];
    const valid=d?.flow_status==='estimated'&&Array.isArray(d.flow_routes)&&d.flow_power_w&&
        d.flow_routes.every(route=>knownRoutes.includes(route)&&Number.isFinite(d.flow_power_w[route])&&d.flow_power_w[route]>0);
    const sources={solar:d?.solar_w>0,grid:d?.grid_w>0,battery:d?.battery_present&&d?.battery_w>0};
    const destinations={home:d?.load_w>0,grid:d?.grid_w<0,battery:d?.battery_present&&d?.battery_w<0};
    const routes=valid?d.flow_routes.filter(route=>{const [source,destination]=route.split('-');return sources[source]&&destinations[destination]}):[];
    for(const line of document.querySelectorAll('.flow-route'))line.toggleAttribute('hidden',!routes.includes(line.dataset.route));
    for(const label of document.querySelectorAll('.flow-label')){
        const route=label.dataset.route,visible=routes.includes(route);
        label.toggleAttribute('hidden',!visible);
        if(visible){
            const value=fmt(d.flow_power_w[route]);
            const description=route.replace('-',' to ')+', estimated '+value;
            label.textContent='~'+value;label.setAttribute('aria-label',description);label.title=description;
        }
    }
    let message;
    if(valid&&routes.length!==d.flow_routes.length)message='Some flow paths do not match live readings.';
    else if(valid)
        message=routes.length?'':'No power flow detected.';
    else if(d?.flow_status==='unbalanced')message='Flow paths unavailable: power readings do not balance.';
    else if(d?.flow_status==='estimated')message='Flow paths unavailable: invalid route readings.';
    else message='Flow paths unavailable: complete power readings are needed.';
    el('flow-message').hidden=!message;
    if(el('flow-message').textContent!==message)el('flow-message').textContent=message;
    positionHomeRoutes();
}
function positionHomeRoutes(){
    const body=document.querySelector('.flow-body').getBoundingClientRect();
    const solar=document.querySelector('.flow-solar').getBoundingClientRect();
    const home=document.querySelector('.flow-home').getBoundingClientRect();
    const homeIcon=document.querySelector('.flow-home .flow-icon').getBoundingClientRect();
    const grid=document.querySelector('.flow-grid').getBoundingClientRect();
    const battery=document.querySelector('.battery-large').getBoundingClientRect();
    if(!body.width||!body.height)return;
    const x=(value)=>(value-body.left)*300/body.width,y=(value)=>(value-body.top)*300/body.height;
    const center=x(solar.left+solar.width/2),solarBottom=y(solar.bottom)+1.5;
    const homeRight=x(home.right)+1.5;
    const homeMiddle=y(homeIcon.top+homeIcon.height/2),gridTop=y(grid.top)-1.5;
    const batteryLeft=battery.width?x(battery.left)-1.5:155;
    const offset=8;
    const left=center-offset,right=center+offset;
    const solarHome=homeMiddle-offset,gridHome=homeMiddle+offset;
    const batteryY=value=>battery.height?Math.max(y(battery.top)+3,Math.min(y(battery.bottom)-3,value)):value;
    const active=route=>!document.querySelector(`.flow-route[data-route="${route}"]`).hasAttribute('hidden');
    const splitCharging=active('solar-battery')&&active('grid-battery');
    const solarBattery=batteryY(homeMiddle-(splitCharging?offset:0));
    const gridBattery=batteryY(homeMiddle+(splitCharging?offset:0));
    const batteryGrid=batteryY(homeMiddle+(active('battery-home')?offset:0));
    const radius=(horizontal,vertical)=>Math.max(0,Math.min(8,horizontal/2,vertical/2));
    const solarHomeRadius=radius(left-homeRight,solarHome-solarBottom);
    const gridHomeRadius=radius(left-homeRight,gridTop-gridHome);
    const solarBatteryRadius=radius(batteryLeft-right,solarBattery-solarBottom);
    const gridBatteryRadius=radius(batteryLeft-right,gridTop-gridBattery);
    const batteryGridRadius=radius(batteryLeft-right,gridTop-batteryGrid);
    const arrow=(route,startX,startY,endX,endY)=>{
        const dx=endX-startX,dy=endY-startY,length=Math.hypot(dx,dy);
        if(!length)return;
        const ux=dx/length,uy=dy/length,bx=endX-6*ux,by=endY-6*uy;
        document.querySelector(`[data-route="${route}"] .flow-arrow`).setAttribute('points',
            `${bx-3*uy},${by+3*ux} ${bx+3*uy},${by-3*ux} ${endX},${endY}`);
    };
    const label=(route,labelX,labelY)=>{
        const item=document.querySelector(`.flow-label[data-route="${route}"]`);
        item.style.left=(labelX/3)+'%';item.style.top=(labelY/3)+'%';
    };
    el('path-solar-home').setAttribute('d',`M${left} ${solarBottom} V${solarHome-solarHomeRadius} Q${left} ${solarHome} ${left-solarHomeRadius} ${solarHome} H${homeRight}`);
    arrow('solar-home',left-solarHomeRadius,solarHome,homeRight,solarHome);
    label('solar-home',left,(solarBottom+solarHome)/2);
    el('path-grid-home').setAttribute('d',`M${left} ${gridTop} V${gridHome+gridHomeRadius} Q${left} ${gridHome} ${left-gridHomeRadius} ${gridHome} H${homeRight}`);
    arrow('grid-home',left-gridHomeRadius,gridHome,homeRight,gridHome);
    label('grid-home',left,(3*gridTop+gridHome)/4);
    el('path-battery-home').setAttribute('d',`M${batteryLeft} ${homeMiddle} H${homeRight}`);
    arrow('battery-home',batteryLeft,homeMiddle,homeRight,homeMiddle);
    label('battery-home',(batteryLeft+center)/2,homeMiddle);
    el('path-solar-grid').setAttribute('d',`M${center} ${solarBottom} V${gridTop}`);
    arrow('solar-grid',center,solarBottom,center,gridTop);
    label('solar-grid',center,homeMiddle);
    el('path-solar-battery').setAttribute('d',`M${right} ${solarBottom} V${solarBattery-solarBatteryRadius} Q${right} ${solarBattery} ${right+solarBatteryRadius} ${solarBattery} H${batteryLeft}`);
    arrow('solar-battery',right+solarBatteryRadius,solarBattery,batteryLeft,solarBattery);
    label('solar-battery',(right+batteryLeft)/2,solarBattery);
    el('path-grid-battery').setAttribute('d',`M${right} ${gridTop} V${gridBattery+gridBatteryRadius} Q${right} ${gridBattery} ${right+gridBatteryRadius} ${gridBattery} H${batteryLeft}`);
    arrow('grid-battery',right+gridBatteryRadius,gridBattery,batteryLeft,gridBattery);
    label('grid-battery',(right+batteryLeft)/2,gridBattery);
    el('path-battery-grid').setAttribute('d',`M${batteryLeft} ${batteryGrid} H${right+batteryGridRadius} Q${right} ${batteryGrid} ${right} ${batteryGrid+batteryGridRadius} V${gridTop}`);
    arrow('battery-grid',right,batteryGrid+batteryGridRadius,right,gridTop);
    label('battery-grid',(right+batteryLeft)/2,batteryGrid);
}
function batterySource(d){
    return (d?.gateways||[]).find(g=>g.battery_soc!=null||g.battery_w!=null)?.gateway_id;
}
function batteryInventoryUnavailable(message){
    el('battery-list').replaceChildren();
    el('battery-energy').textContent='Stored energy unavailable';
    el('battery-inventory-message').textContent=message;el('battery-inventory-message').hidden=false;
}
function renderBatteries(data){
    const labels={charging:'Charging',discharging:'Discharging',idle:'Idle',other:'Other'};
    const items=data.batteries.map((battery,index)=>{
        const item=document.createElement('div'),name=document.createElement('strong'),bar=document.createElement('div'),
            fill=document.createElement('span'),state=document.createElement('small');
        const charge=battery.soc==null?'—':battery.soc.toFixed(0)+'%';
        item.className='battery-item';item.dataset.state=battery.state;item.setAttribute('role','group');
        item.setAttribute('aria-label','Battery '+(index+1)+', '+charge+', '+labels[battery.state]);
        item.title='Battery '+(index+1)+' · '+(battery.last_reported==null?'Report time unavailable':
            'Reported at '+new Date(battery.last_reported*1000).toLocaleString());
        name.textContent=charge;
        bar.className='battery-bar';bar.setAttribute('aria-hidden','true');fill.style.height=(battery.soc??0)+'%';bar.append(fill);
        state.textContent=labels[battery.state];item.append(bar,name,state);return item;
    });
    el('battery-list').replaceChildren(...items);
    el('battery-energy').textContent=data.stored_wh_estimate==null?'Stored energy unavailable':
        (data.stored_wh_estimate/1000).toFixed(2)+' kWh';
    el('battery-inventory-message').hidden=!!data.batteries.length;
    el('battery-inventory-message').textContent=data.batteries.length?'':'No batteries reported.';
}
function renderPhaseLoads(data){
    const phases=data?.phase_load_w,scale=data?.phase_scale_w;
    const names=phases&&typeof phases==='object'&&!Array.isArray(phases)?Object.keys(phases).sort():[];
    const valid=names.length>=1&&names.length<=3&&names.every((name,index)=>name==='ABC'[index]&&
        (phases[name]===null||(Number.isFinite(phases[name])&&phases[name]>=0)));
    const validScale=Number.isFinite(scale)&&scale>0&&valid&&names.every(name=>phases[name]===null||phases[name]<=scale);
    el('phase-scale').textContent=validScale?(scale/1000).toFixed(0)+' kW':'';
    if(valid)el('phase-scale').style.left='calc('+(100*(2*names.length-.5)/(2*names.length+1))+'% + 6px)';
    el('phase-message').hidden=valid&&validScale;
    el('phase-message').textContent=valid?'Phase scale unavailable':'Phase loads unavailable';
    el('phase-bars').replaceChildren(...(valid?names.map(name=>{
        const value=phases[name],column=document.createElement('div'),label=document.createElement('span'),
            track=document.createElement('span'),fill=document.createElement('span'),reading=document.createElement('span');
        column.className='phase-column';column.setAttribute('role','group');
        column.setAttribute('aria-label','Phase '+name+' consumption '+(value===null?'unavailable':fmt(value)));
        label.className='phase-name';label.textContent=name;
        track.className='phase-track';track.setAttribute('aria-hidden','true');
        fill.className='phase-fill';fill.style.height=validScale&&value!==null?(100*value/scale)+'%':'0%';track.append(fill);
        reading.className='phase-value';reading.textContent=value===null?'—':fmt(value);
        column.append(label,track,reading);return column;
    }):[]));
}
let batteryUpdating=false;
async function updateBatteryInventory(){
    if(batteryUpdating||!lastLive?.battery_present)return;
    const source=batterySource(lastLive);
    if(!source){batteryInventoryUnavailable('Battery gateway unavailable.');return}
    batteryUpdating=true;
    try{
        const data=await getApi('/api/batteries');
        if(!lastLive?.battery_present||batterySource(lastLive)!==source)return;
        if(!data||data.gateway_id!==source||!Array.isArray(data.batteries)||!data.batteries.every(b=>b&&
            ['charging','discharging','idle','other'].includes(b.state)&&
            (b.soc==null||(Number.isFinite(b.soc)&&b.soc>=0&&b.soc<=100))&&
            (b.last_reported==null||(Number.isFinite(b.last_reported)&&b.last_reported>0)))||
            !(data.stored_wh_estimate==null||(Number.isFinite(data.stored_wh_estimate)&&data.stored_wh_estimate>=0)))
            throw Error('/api/batteries: invalid response');
        renderBatteries(data);
    }catch(error){
        if(lastLive?.battery_present&&batterySource(lastLive)===source)
            batteryInventoryUnavailable('Battery details unavailable: '+error.message);
    }finally{batteryUpdating=false}
}
function live(d){
    el('solar').textContent=fmt(d.solar_w);el('load').textContent=fmt(d.load_w);
    renderPhaseLoads(d);
    renderPhaseSummary(d);
    el('grid').textContent=fmt(d.grid_w==null?null:Math.abs(d.grid_w));
    el('grid-state').textContent=d.grid_w==null?'Unknown':d.grid_w>0?'Importing':d.grid_w<0?'Exporting':'Idle';
    el('solar-state').textContent=d.solar_w==null?'Unknown':d.solar_w>0?'Producing':'Idle';
    el('load-state').textContent=d.load_w==null?'Unknown':d.load_w>0?'Consuming':'Idle';
    el('battery-monitor').hidden=!d.battery_present;
    renderFlow(d);
    if(d.battery_present){
        const soc=d.battery_soc;
        const state=d.battery_w==null?'other':d.battery_w>0?'discharging':d.battery_w<0?'charging':'idle';
        el('soc').textContent=soc==null?'—':soc.toFixed(0)+'%';
        el('battery-fill').style.height=(soc??0)+'%';
        const graphic=el('battery-fill').parentElement;
        graphic.dataset.state=state;
        graphic.setAttribute('aria-label',soc==null?'Combined battery charge unavailable':
            'Combined battery charge '+soc.toFixed(0)+'%, '+state);
        el('runtime').textContent=d.battery_runtime_hours==null?'':'To reserve: '+d.battery_runtime_hours.toFixed(1)+' h';
    }
    renderSources(d.gateways);
    el('updated').textContent=d.gateways.length?'Updated '+new Date().toLocaleTimeString():'No samples yet';
}
function chart(history){
    for(const [mode,id] of [['detail','chart-live-plot'],['daily','chart-daily-plot']])
        drawChart(history,mode,el(id));
}
function drawChart(history,mode,c){
    const dpr=(devicePixelRatio||1)*dashboardScale,w=Math.max(280,c.clientWidth),h=Math.max(100,c.clientHeight);
    c.width=w*dpr;c.height=h*dpr;const ctx=c.getContext('2d');ctx.scale(dpr,dpr);
    const t1=Date.now(),today=new Date(t1);
    today.setHours(0,0,0,0);
    const tomorrow=new Date(today);tomorrow.setDate(tomorrow.getDate()+1);
    const t0=mode==='daily'?today.getTime():t1-4*3600000;
    const end=mode==='daily'?tomorrow.getTime():t1,duration=end-t0,bins=new Map();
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
    const allPoints=[...bins.values()].sort((a,b)=>a.time-b.time);
    const points=allPoints.filter(b=>b.time>=t0&&b.time<=t1);
    const recent=new Map((lastLive?.gateways||[]).filter(g=>{
        const age=t1-new Date(g.timestamp).getTime();return age>=0 && age<=15000;
    }).map(g=>[g.gateway_id,g]));
    const liveSoc=recent.get(batterySource)?.battery_soc;
    const hasSoc=points.some(b=>validSoc(b.soc))||validSoc(liveSoc);
    chartHasSoc[mode]=hasSoc;
    if(mode===chartMode)el('legend-battery').hidden=!hasSoc;
    const right=w-(hasSoc?45:15);
    const solarCurrent=history.solar_sources.length&&history.solar_sources.every(id=>recent.has(id)&&validPower(recent.get(id).solar_w))
        ?history.solar_sources.reduce((sum,id)=>sum+recent.get(id).solar_w,0):null;
    const site=recent.get(history.site_meter);
    const palette=getComputedStyle(c);
    const series=[
        {color:palette.getPropertyValue('--color-solar').trim(),value:b=>history.solar_sources.length&&b.seen.size===history.solar_sources.length?b.solar:null,current:solarCurrent},
        {color:palette.getPropertyValue('--color-home').trim(),value:b=>b.load,current:site?.load_w},
        {color:palette.getPropertyValue('--color-grid').trim(),value:b=>b.grid,current:site?.grid_w}
    ];
    if(mode==='daily')renderStatistics(allPoints.filter(b=>b.time>=t1-chartHours*3600000&&b.time<=t1),series[0].value);
    let min=0,max=0;
    for(const s of series){
        for(const b of points){const v=s.value(b);if(validPower(v)){min=Math.min(min,v);max=Math.max(max,v)}}
        if(validPower(s.current)){min=Math.min(min,s.current);max=Math.max(max,s.current)}
    }
    if(min===max)max=1000;
    const decimals=Math.min(3,Math.max(1,Math.ceil(-Math.log10((max-min)/4000))));
    const x=t=>{
        const age=Math.max(0,Math.min(duration,t1-t));
        const fraction=mode==='detail'?1-Math.log1p(age/120000)/Math.log1p(duration/120000):
            Math.max(0,Math.min(1,(t-t0)/duration));
        return 45+fraction*(right-45);
    },y=v=>20+(max-v)/(max-min)*(h-55);
    ctx.strokeStyle='#84919a';ctx.fillStyle='#f4f6f7';ctx.font='12px Arial';
    for(let i=0;i<5;i++){const v=max-(max-min)*i/4,yy=y(v);ctx.beginPath();ctx.moveTo(45,yy);ctx.lineTo(right,yy);ctx.stroke();ctx.fillText(Number((v/1000).toFixed(decimals)).toFixed(decimals)+'k',2,yy+4)}
    if(hasSoc){
        ctx.fillStyle=palette.getPropertyValue('--color-battery').trim();
        for(let i=0;i<5;i++)ctx.fillText((100-i*25)+'%',right+6,20+i*(h-55)/4+4);
        ctx.fillStyle='#f4f6f7';
    }
    const axisLabelX=(label,t)=>{
        const width=ctx.measureText(label).width;
        return Math.max(0,Math.min(w-width,x(t)-width/2));
    };
    const axisLabel=(label,t)=>ctx.fillText(label,axisLabelX(label,t),h-8);
    if(mode==='detail'){
        for(const age of [240,60,30,5,0]){
            const label=age===0?'Now':age>=60?'-'+(age/60)+'h':'-'+age+'m';
            axisLabel(label,t1-age*60000);
        }
    }else if(mode==='daily'){
        const hourLabel=t=>{
            const hour=new Date(t).getHours();
            return (hour%12||12)+(hour<12?'am':'pm');
        };
        const first=hourLabel(t0),last=hourLabel(end),lastX=axisLabelX(last,end);
        axisLabel(first,t0);
        let previousEnd=axisLabelX(first,t0)+ctx.measureText(first).width;
        for(let t=t0+3600000;t<end;t+=3600000){
            const label=hourLabel(t),left=axisLabelX(label,t),labelEnd=left+ctx.measureText(label).width;
            if(left>=previousEnd+4&&labelEnd+4<=lastX){
                axisLabel(label,t);previousEnd=labelEnd;
            }
        }
        axisLabel(last,end);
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
        ctx.strokeStyle=palette.getPropertyValue('--color-battery').trim();ctx.fillStyle=ctx.strokeStyle;ctx.lineWidth=2;ctx.beginPath();let previous=null;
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
        const firstLive=!lastLive,previousBatterySource=batterySource(lastLive);
        live(d);lastLive=d;
        if(d.battery_present&&(firstLive||batterySource(d)!==previousBatterySource)){
            batteryInventoryUnavailable('Loading batteries…');updateBatteryInventory();
        }
        if(firstLive && lastHistory)chart(lastHistory);
        liveErrors=Object.entries(d.errors).map(([name,message])=>name+': '+message);
        liveStatus=d.gateways.length?'Live':'Waiting for gateway';
    }catch(error){
        lastLive=null;liveStatus='Disconnected';liveErrors=[error.message];
        for(const k of ['solar','load','grid'])el(k).textContent='—';
        el('battery-monitor').hidden=true;batteryInventoryUnavailable('Battery details unavailable.');
        renderPhaseLoads(null);
        renderPhaseSummary(null);
        renderFlow(null);renderSources([]);el('updated').textContent='Live data unavailable';
        el('solar-state').textContent='Unknown';el('load-state').textContent='Unknown';el('grid-state').textContent='Unknown';
    }finally{liveUpdating=false;renderNotices()}
}
async function updateHistory(){
    if(historyUpdating){historyPending=true;return}
    historyUpdating=true;const selectedHours=chartHours,requestedHours=Math.max(chartHours,25);
    try{
        const data=await getApi('/api/history?hours='+requestedHours);
        if(selectedHours!==chartHours){historyPending=true;return}
        if(!data || !Array.isArray(data.samples) || !Array.isArray(data.solar_sources))throw Error('/api/history: invalid response');
        lastHistory=data;chart(data);historyError=null;
    }catch(error){
        if(selectedHours!==chartHours){historyPending=true;return}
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
    el('statistics-range').textContent='Last '+label+' · interval averages';
    el('statistics-range').title='Based on recorded interval averages; missing data is excluded.';
}
let chartAutoCycle=false,chartCycleSeconds=10,chartCycleTimer=null;
function validChartSettings(settings){
    return settings&&[1,6,12,24,48,168].includes(settings.chart_range_hours)&&
        typeof settings.chart_auto_cycle==='boolean'&&Number.isInteger(settings.chart_cycle_seconds)&&
        settings.chart_cycle_seconds>=1&&settings.chart_cycle_seconds<=3600&&
        Number.isInteger(settings.phase_increment_kw)&&settings.phase_increment_kw>=1&&settings.phase_increment_kw<=1000;
}
function resetChartCycle(){
    clearInterval(chartCycleTimer);
    chartCycleTimer=chartAutoCycle?setInterval(()=>{
        setChartMode(chartMode==='detail'?'daily':'detail',false);
    },chartCycleSeconds*1000):null;
}
function setChartMode(mode,restartTimer=true){
    chartMode=mode;el('chart-track').dataset.mode=mode;
    el('legend-battery').hidden=!chartHasSoc[mode];
    for(const [button,plot,value] of [
        ['chart-detail','chart-live-plot','detail'],['chart-daily-button','chart-daily-plot','daily']]){
        el(button).setAttribute('aria-pressed',String(mode===value));
        el(plot).setAttribute('aria-hidden',String(mode!==value));
    }
    if(restartTimer)resetChartCycle();
}
async function loadChartSettings(){
    try{
        const settings=await getApi('/api/settings');
        if(!validChartSettings(settings))throw Error('Invalid chart settings');
        const changed=chartHours!==settings.chart_range_hours;
        setChartRange(settings.chart_range_hours);
        chartAutoCycle=settings.chart_auto_cycle;chartCycleSeconds=settings.chart_cycle_seconds;
        el('chart-auto-cycle').checked=chartAutoCycle;el('chart-cycle-seconds').value=String(chartCycleSeconds);
        el('phase-increment').value=String(settings.phase_increment_kw);
        resetChartCycle();
        el('chart-warning').hidden=true;
        return changed;
    }catch(error){
        el('chart-warning').textContent='Unable to load display settings: '+error.message;
        el('chart-warning').hidden=false;
        return false;
    }
}
el('chart-settings-form').addEventListener('submit',async event=>{
    event.preventDefault();
    const button=el('chart-settings-save');button.disabled=true;
    try{
        const settings=await setupRequest('/api/settings',{method:'PUT',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({chart_range_hours:Number(el('chart-range').value),
                chart_auto_cycle:el('chart-auto-cycle').checked,
                chart_cycle_seconds:Number(el('chart-cycle-seconds').value),
                phase_increment_kw:Number(el('phase-increment').value)})});
        if(!validChartSettings(settings))throw Error('Invalid chart settings response');
        setChartRange(settings.chart_range_hours);lastHistory=null;el('chart-warning').hidden=true;
        chartAutoCycle=settings.chart_auto_cycle;chartCycleSeconds=settings.chart_cycle_seconds;resetChartCycle();
        el('chart-settings-message').textContent='Display settings saved.';updateHistory();updateLive();
    }catch(error){el('chart-settings-message').textContent='Unable to save display settings: '+error.message}
    finally{button.disabled=false}
});
for(const [id,mode] of [['chart-detail','detail'],['chart-daily-button','daily']])
    el(id).addEventListener('click',()=>setChartMode(mode));
function renderAdditionalSummary(data){
    const fields=[['produced-seven-days','produced_seven_days_wh'],['produced-lifetime','produced_lifetime_wh'],
        ['consumed-seven-days','consumed_seven_days_wh'],['consumed-lifetime','consumed_lifetime_wh']];
    for(const [id,key] of fields){
        const value=data?.[key];
        el('energy-'+id).textContent=Number.isFinite(value)&&value>=0?(value/1000).toFixed(2)+' kWh':'—';
    }
    const metric=value=>Number.isFinite(value)?value.toFixed(2):'—';
    const grid=Array.isArray(data?.grid_phases)?data.grid_phases:[];
    const gridItems=grid.map(phase=>{
        const row=document.createElement('tr');
        for(const value of [phase.phase,metric(phase.voltage_v),metric(phase.current_a),metric(phase.frequency_hz),
            metric(phase.active_w),metric(phase.reactive_var)]){
            const cell=document.createElement('td');cell.textContent=value;row.append(cell);
        }
        return row;
    });
    if(!gridItems.length){
        const row=document.createElement('tr'),cell=document.createElement('td');
        cell.colSpan=6;cell.textContent='Grid measurements unavailable.';row.append(cell);gridItems.push(row);
    }
    el('grid-measurements').replaceChildren(...gridItems);
    const net=data?.net_electrical;
    el('grid-net').textContent=net?'Net: '+metric(net.apparent_va)+' VA · '+metric(net.reactive_var)+' var · PF '+metric(net.power_factor):'Net measurements unavailable.';
    const equipment=Array.isArray(data?.equipment)?data.equipment:[];
    const equipmentItems=equipment.map(group=>{
        const li=document.createElement('li'),name=group.type==='ENCHARGE'?'Batteries':'System controllers';
        li.textContent=name+': '+group.communicating+' of '+group.count+' communicating'+
            (group.unknown?' ('+group.unknown+' unknown)':'');return li;
    });
    if(equipmentItems.length){const list=document.createElement('ul');list.append(...equipmentItems);el('equipment-summary').replaceChildren(list)}
    else el('equipment-summary').textContent='Equipment communication unavailable.';
}
let energyRequest=0;
async function loadEnergy(){
    const request=++energyRequest,fields=['produced','consumed','imported','exported','stored'];
    try{
        const data=await getApi('/api/energy-summary');
        if(request!==energyRequest)return;
        if(!Array.isArray(data.errors))throw Error('Invalid energy response');
        renderAdditionalSummary(data);
        for(const name of fields){
            const value=data[name==='stored'?'stored_wh_estimate':name+'_wh'];
            el('energy-'+name).textContent=typeof value==='number' && Number.isFinite(value)?(value/1000).toFixed(2)+' kWh':'—';
        }
        el('energy-message').textContent=data.errors.length?'Some gateway measurements are unavailable: '+data.errors.join('; '):'Totals refresh every five minutes; stored is estimated. Phase peaks use available raw readings from the last 24 hours.';
    }catch(error){
        if(request!==energyRequest)return;
        renderAdditionalSummary(null);
        for(const name of fields)el('energy-'+name).textContent='—';
        el('energy-message').textContent='Energy totals unavailable: '+error.message;
    }
}
function fitDashboard(){
    dashboardScale=window.innerHeight>window.innerWidth?1:Math.min(window.innerWidth/1600,window.innerHeight/900);
    document.documentElement.style.setProperty('--dashboard-scale',String(dashboardScale));
}
const summaryPanel=document.querySelector('.summary-panel'),summaryContent=el('summary-content');
let summaryFitFrame=null;
function scheduleSummaryFit(){
    if(summaryFitFrame!=null)return;
    summaryFitFrame=requestAnimationFrame(()=>{
        summaryFitFrame=null;
        const panel=summaryPanel.getBoundingClientRect(),style=getComputedStyle(summaryPanel);
        if(!panel.width||!panel.height)return;
        const bottom=panel.bottom-(parseFloat(style.paddingBottom)+parseFloat(style.borderBottomWidth))*dashboardScale;
        const fits=zoom=>{
            summaryContent.style.zoom=String(zoom);
            return summaryContent.getBoundingClientRect().bottom<=bottom;
        };
        if(fits(1))return;
        let low=.001,high=1;
        for(let i=0;i<14;i++){
            const middle=(low+high)/2;
            if(fits(middle))low=middle;else high=middle;
        }
        summaryContent.style.zoom=String(low);
    });
}
const flowPanel=document.querySelector('.flow-panel');
let flowFitFrame=null;
function scheduleFlowFit(){
    if(flowFitFrame!=null)return;
    flowFitFrame=requestAnimationFrame(()=>{
        flowFitFrame=null;
        if(window.innerHeight<=window.innerWidth){flowPanel.style.removeProperty('zoom');return}
        const bounds=flowPanel.getBoundingClientRect();
        if(!bounds.width||!bounds.height)return;
        const currentZoom=Number(getComputedStyle(flowPanel).zoom);
        const available=Math.max(1,window.innerHeight-bounds.top-window.scrollY-6);
        const zoom=Math.max(.1,Math.min(1,Math.floor(available/(bounds.height/currentZoom)*1000)/1000));
        if(zoom!==currentZoom)flowPanel.style.zoom=String(zoom);
    });
}
fitDashboard();
const summaryFitObserver=new ResizeObserver(scheduleSummaryFit);
summaryFitObserver.observe(summaryPanel);summaryFitObserver.observe(summaryContent);
scheduleSummaryFit();
const flowFitObserver=new ResizeObserver(scheduleFlowFit);
for(const node of [flowPanel,document.querySelector('header'),el('notices')])flowFitObserver.observe(node);
scheduleFlowFit();
const flowResizeObserver=new ResizeObserver(positionHomeRoutes);
flowResizeObserver.observe(document.querySelector('.flow-body'));
flowResizeObserver.observe(document.querySelector('.flow-home'));
flowResizeObserver.observe(document.querySelector('.flow-grid'));
flowResizeObserver.observe(document.querySelector('.flow-solar'));
flowResizeObserver.observe(document.querySelector('.battery-large'));
new ResizeObserver(()=>{if(lastHistory)chart(lastHistory)}).observe(document.querySelector('.chart-viewport'));
let selectedPanel='flow-panel';
function applyPanelMode(){
    const portrait=window.matchMedia('(orientation: portrait)').matches;
    for(const button of document.querySelectorAll('.panel-tabs button')){
        const selected=button.dataset.panel===selectedPanel;
        document.querySelector('.'+button.dataset.panel).hidden=portrait&&!selected;
        button.setAttribute('aria-pressed',String(selected));
    }
    scheduleFlowFit();scheduleSummaryFit();
    if(lastHistory&&(!portrait||selectedPanel==='chart-panel'))chart(lastHistory);
    requestAnimationFrame(positionHomeRoutes);
}
for(const button of document.querySelectorAll('.panel-tabs button'))
    button.addEventListener('click',()=>{selectedPanel=button.dataset.panel;applyPanelMode()});
applyPanelMode();
loadGateways().catch(()=>{});
loadChartSettings().finally(()=>updateHistory());
updateLive();
loadEnergy();
setInterval(updateLive,5000);
setInterval(updateBatteryInventory,10000);
setInterval(updateHistory,60000);
setInterval(loadEnergy,300000);
window.addEventListener('resize',()=>{fitDashboard();applyPanelMode()});
