const el=id=>document.getElementById(id);
const fmt=v=>v==null?'—':Math.abs(v)>=1000?(v/1000).toFixed(2)+' kW':
    v!==0&&Math.abs(v)<1?Number(v.toPrecision(3))+' W':Math.round(v)+' W';
let chartHours=24,chartMode='detail',lastHistory=null,lastLive=null,lastTariff=null;
// All times are shown in the configured zone, or this device's zone when set to 'auto'.
const deviceZone=Intl.DateTimeFormat().resolvedOptions().timeZone;
let timeZone='auto',autoDst=true,zoneFormat=null;
function setTimeZone(zone,dst){
    timeZone=zone;autoDst=dst;zoneFormat=null;
}
function rawOffset(t){
    zoneFormat??=new Intl.DateTimeFormat('en-US',{timeZone:timeZone==='auto'?deviceZone:timeZone,hourCycle:'h23',
        year:'numeric',month:'numeric',day:'numeric',hour:'numeric',minute:'numeric',second:'numeric'});
    const p=Object.fromEntries(zoneFormat.formatToParts(t).map(part=>[part.type,Number(part.value)]));
    return Date.UTC(p.year,p.month-1,p.day,p.hour,p.minute,p.second)-Math.floor(t/1000)*1000;
}
function zoneOffset(t){
    if(autoDst)return rawOffset(t);
    const year=new Date(t).getUTCFullYear();
    return Math.min(rawOffset(Date.UTC(year,0,1)),rawOffset(Date.UTC(year,6,1)));
}
// A Date whose UTC fields hold the local wall-clock time.
const wallTime=t=>new Date(t+zoneOffset(t));
function startOfDay(t,addDays=0){
    const wall=wallTime(t),guess=Date.UTC(wall.getUTCFullYear(),wall.getUTCMonth(),wall.getUTCDate()+addDays);
    return guess-zoneOffset(guess-zoneOffset(guess));
}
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
    batteryCapacityWh=null;renderBatteryTime();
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
            'Reported at '+wallTime(battery.last_reported*1000).toLocaleString([],{timeZone:'UTC'}));
        name.textContent=charge;
        bar.className='battery-bar';bar.setAttribute('aria-hidden','true');fill.style.height=(battery.soc??0)+'%';bar.append(fill);
        state.textContent=labels[battery.state];item.append(bar,name,state);return item;
    });
    el('battery-list').replaceChildren(...items);
    el('battery-energy').textContent=data.stored_wh_estimate==null?'Stored energy unavailable':
        (data.stored_wh_estimate/1000).toFixed(2)+' kW';
    const capacityChanged=batteryCapacityWh!==data.capacity_wh;
    batteryCapacityWh=data.capacity_wh;renderBatteryTime();
    if(capacityChanged&&lastHistory)chart(lastHistory);
    el('battery-inventory-message').hidden=!!data.batteries.length;
    el('battery-inventory-message').textContent=data.batteries.length?'':'No batteries reported.';
}
function phaseTicks(top){
    const step=[.2,.5,1,2,5,10,20,50,100,200,500].find(value=>top/value<=5)??Math.ceil(top/5);
    const ticks=[];
    // Skip a marker that would crowd the top of the scale.
    for(let i=0;i*step<=top-step/2;i++)ticks.push(Number((i*step).toFixed(1)));
    return [...ticks,top];
}
function renderPhaseLoads(data){
    const phases=data?.phase_load_w,scale=data?.phase_scale_w;
    const names=phases&&typeof phases==='object'&&!Array.isArray(phases)?Object.keys(phases).sort():[];
    const valid=names.length>=1&&names.length<=3&&names.every((name,index)=>name==='ABC'[index]&&
        (phases[name]===null||(Number.isFinite(phases[name])&&phases[name]>=0)));
    const validScale=Number.isFinite(scale)&&scale>0&&valid;
    el('phase-scale').replaceChildren(...(validScale?phaseTicks(scale/1000).map(value=>{
        const tick=document.createElement('span');
        tick.textContent=value+' kW';tick.style.bottom=100*value*1000/scale+'%';return tick;
    }):[]));
    el('phase-message').hidden=valid&&validScale;
    el('phase-message').textContent=valid?'Phase scale unavailable':'Phase loads unavailable';
    el('phase-bars').replaceChildren(...(valid?names.map(name=>{
        const value=phases[name],column=document.createElement('div'),label=document.createElement('span'),
            track=document.createElement('span'),fill=document.createElement('span'),reading=document.createElement('span');
        column.className='phase-column';column.setAttribute('role','group');
        column.setAttribute('aria-label','Phase '+name+' consumption '+(value===null?'unavailable':fmt(value)));
        label.className='phase-name';label.textContent=name;
        track.className='phase-track';track.setAttribute('aria-hidden','true');
        fill.className='phase-fill';fill.style.height=validScale&&value!==null?Math.min(100,100*value/scale)+'%':'0%';track.append(fill);
        reading.className='phase-value';reading.textContent=value===null?'—':fmt(value);
        column.append(label,track,reading);return column;
    }):[]));
}
// Estimate at the present combined power of all batteries, as [time or state, caption].
function batteryTime(soc,power,reserve,capacityWh){
    if(![soc,power].every(Number.isFinite))return [];
    if(soc>=100&&power<=50)return ['','Fully charged'];
    if(Math.abs(power)<=50)return ['','Idle'];
    const charging=power<0;
    if(!charging&&!Number.isFinite(reserve))return [];
    const percent=charging?100-soc:soc-reserve;
    if(percent<=0)return ['',charging?'Fully charged':'At reserve'];
    if(!(capacityWh>0))return [];
    const minutes=Math.round(percent/100*capacityWh/Math.abs(power)*60);
    const duration=(minutes>=60?Math.floor(minutes/60)+'h ':'')+minutes%60+'m';
    return [duration,charging?'until full':'to reserve'];
}
function renderBatteryTime(){
    const [duration,label]=lastLive?.battery_present?batteryTime(lastLive.battery_soc,lastLive.battery_w,
        lastLive.battery_reserve_percent,batteryCapacityWh):[];
    el('runtime-value').textContent=duration??'';
    el('runtime-label').textContent=label??'';
}
let batteryUpdating=false,batteryCapacityWh=null;
async function updateBatteryInventory(){
    if(batteryUpdating||!lastLive?.battery_present)return;
    const source=batterySource(lastLive);
    if(!source){batteryInventoryUnavailable('Battery gateway unavailable.');return}
    batteryUpdating=true;
    try{
        const data=await getApi('/api/batteries',60000);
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
    }
    renderSources(d.gateways);
    el('updated').textContent=d.gateways.length?'Updated '+wallTime(Date.now()).toLocaleTimeString([],{timeZone:'UTC'}):'No samples yet';
}
function money(value,digits=2){
    const code=lastTariff?.currency;
    const options={minimumFractionDigits:2,maximumFractionDigits:digits};
    if(code)Object.assign(options,{style:'currency',currency:code,currencyDisplay:'narrowSymbol'});
    return new Intl.NumberFormat(undefined,options).format(value);
}
function renderTariff(){
    const data=lastTariff;
    el('tariff-now').hidden=!data;
    if(data)el('tariff-rate').textContent=money(data.rate,4)+'/kWh'+(data.until?' until '+data.until:'');
    for(const [suffix,period] of [['',data?.today],['-seven-days',data?.seven_days],['-billing',lastBilling]]){
        const show=(id,value)=>el(id+suffix).textContent=Number.isFinite(value)?money(value):'—';
        show('value-produced',period?.produced_value);
        show('value-consumed',period?.consumed_value);
        show('tariff-cost',period?.cost);
        show('tariff-credit',period?.credit);
        show('tariff-net',Number.isFinite(period?.cost)?period.cost-period.credit:null);
    }
    const day=(iso,options)=>new Date(iso+'T00:00Z').toLocaleDateString([],{...options,timeZone:'UTC'});
    el('tariff-note').textContent=lastBilling?'Billing cycle is '+day(lastBilling.start,{day:'numeric',month:'short'})+
        ' – '+day(lastBilling.end,{day:'numeric',month:'short',year:'numeric'}):
        data?'':'Tariff unavailable from the site gateway.';
    showFeedInRate();
}
let feedInRate=0;
// A rate supplied by the gateway takes priority over the configured one.
function showFeedInRate(){
    const input=el('feed-in-rate'),supplied=!!lastTariff?.feed_in_from_gateway;
    input.disabled=supplied;
    input.title=supplied?'Supplied by the gateway':'Used because the gateway supplies no feed-in tariff';
    if(document.activeElement!==input)input.value=String(supplied?lastTariff.sell:feedInRate);
}
let lastBilling=null;
function renderBilling(){
    const data=lastBilling;
    for(const name of ['produced','consumed'])
        el('energy-'+name+'-billing').textContent=Number.isFinite(data?.[name+'_kwh'])?data[name+'_kwh'].toFixed(2)+' kWh':'—';
    renderTariff();
}
async function loadBilling(){
    try{
        const data=await getApi('/api/billing?tz='+encodeURIComponent(deviceZone),60000);
        lastBilling=data.available?data:null;
    }catch{lastBilling=null}
    renderBilling();
}
async function loadTariff(){
    try{
        const data=await getApi('/api/tariff?tz='+encodeURIComponent(deviceZone),60000);
        lastTariff=data.available?data:null;
    }catch{lastTariff=null}
    renderTariff();
    if(lastHistory)chart(lastHistory);
}
// Label each tariff period, with a vertical line where the rate changes.
function drawTariffPeriods(ctx,t0,end,x,h){
    const periods=[];
    for(const band of lastTariff?.bands??[]){
        const start=Math.max(t0,Date.parse(band.start)),stop=Math.min(end,Date.parse(band.end));
        if(!(stop>start))continue;
        const previous=periods[periods.length-1];
        // Bands split at midnight can share a rate.
        if(previous&&previous.rate===band.rate&&previous.stop===start)previous.stop=stop;
        else periods.push({start,stop,rate:band.rate});
    }
    ctx.save();ctx.font='11px Arial';ctx.textAlign='center';
    ctx.strokeStyle=ctx.fillStyle='#d9b26a';ctx.lineWidth=1;
    for(const period of periods){
        const left=x(period.start),width=x(period.stop)-left;
        if(period.start>t0){ctx.beginPath();ctx.moveTo(left,4);ctx.lineTo(left,h-35);ctx.stroke()}
        const label=money(period.rate,4);
        if(width>ctx.measureText(label).width+4)ctx.fillText(label,left+width/2,13);
    }
    ctx.restore();
}
function chart(history){
    for(const [mode,id] of [['detail','chart-live-plot'],['daily','chart-daily-plot']])
        drawChart(history,mode,el(id));
}
// Weighted moving average; the window shrinks at segment ends so first and latest readings stay exact.
function smoothSegment(segment){
    return segment.map((point,i)=>{
        const radius=Math.min(2,i,segment.length-1-i);
        let sum=0,total=0;
        for(let j=-radius;j<=radius;j++){const weight=radius+1-Math.abs(j);sum+=segment[i+j].v*weight;total+=weight}
        return {...point,v:sum/total};
    });
}
function drawSeries(ctx,points,valueOf,valid,current,t1,x,y){
    const segments=[];let previous=null;
    for(const b of points){
        const v=valueOf(b);
        if(!valid(v)){previous=null;continue}
        if(previous==null||b.time-previous.time>Math.max(previous.interval,b.interval)*1000)segments.push([]);
        segments[segments.length-1].push({t:b.time,v,size:3});previous=b;
    }
    if(valid(current)){
        if(!previous||t1-previous.time>60000)segments.push([]);
        segments[segments.length-1].push({t:t1,v:current,size:4});
    }
    ctx.beginPath();
    for(const segment of segments){
        const line=(chartSmoothing?smoothSegment(segment):segment).map(p=>({px:x(p.t),py:y(p.v),size:p.size}));
        ctx.moveTo(line[0].px,line[0].py);
        for(let i=1;i<line.length;i++){
            const p=line[i],next=line[i+1];
            // Curving towards midpoints rounds corners without overshooting the plotted values.
            if(chartSmoothing&&next)ctx.quadraticCurveTo(p.px,p.py,(p.px+next.px)/2,(p.py+next.py)/2);
            else ctx.lineTo(p.px,p.py);
        }
        for(const p of line)if(!chartSmoothing||p.size===4||line.length===1)
            ctx.fillRect(p.px-Math.floor(p.size/2),p.py-Math.floor(p.size/2),p.size,p.size);
    }
    ctx.stroke();
}
function powerTicks(min,max){
    const step=Math.max(200,Math.ceil((max-min)/800)*200);
    let ticks=[0];
    for(let v=step;v<max;v+=step)ticks.push(v);
    for(let v=-step;v>min;v-=step)ticks.push(v);
    for(const bound of [max,min]){
        if(Math.abs(bound)<step/2)continue;
        ticks=ticks.filter(v=>v===0||Math.abs(bound-v)>=step/2);ticks.push(bound);
    }
    return ticks;
}
function drawChart(history,mode,c){
    const dpr=(devicePixelRatio||1)*dashboardScale,w=Math.max(280,c.clientWidth),h=Math.max(100,c.clientHeight);
    c.width=w*dpr;c.height=h*dpr;const ctx=c.getContext('2d');ctx.scale(dpr,dpr);
    const t1=Date.now(),today=startOfDay(t1),tomorrow=startOfDay(t1,1);
    const t0=mode==='daily'?today:t1-4*3600000;
    const end=mode==='daily'?tomorrow:t1,duration=end-t0,bins=new Map();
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
        const age=t1-new Date(g.timestamp).getTime();return age>=0 && age<=30000;
    }).map(g=>[g.gateway_id,g]));
    const liveSoc=recent.get(batterySource)?.battery_soc;
    const hasSoc=points.some(b=>validSoc(b.soc))||validSoc(liveSoc);
    chartHasSoc[mode]=hasSoc;
    if(mode===chartMode)el('legend-battery').hidden=!hasSoc;
    const right=w-45;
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
    min=Math.floor(min/200)*200;max=Math.ceil(max/200)*200;
    const x=t=>{
        const age=Math.max(0,Math.min(duration,t1-t));
        const fraction=mode==='detail'?1-Math.log1p(age/120000)/Math.log1p(duration/120000):
            Math.max(0,Math.min(1,(t-t0)/duration));
        return 45+fraction*(right-45);
    },y=v=>20+(max-v)/(max-min)*(h-55);
    drawTariffPeriods(ctx,t0,end,x,h);
    ctx.strokeStyle='#84919a';ctx.fillStyle='#f4f6f7';ctx.font='12px Arial';
    for(const v of powerTicks(min,max)){
        const yy=y(v);ctx.beginPath();ctx.moveTo(45,yy);ctx.lineTo(right,yy);ctx.stroke();
        ctx.fillText(v===0?'0kW':(v/1000).toFixed(1)+'kW',2,yy+4);
    }
    const batteryColor=palette.getPropertyValue('--color-battery').trim();
    const ySoc=v=>20+(100-v)/100*(h-55);
    ctx.fillStyle=batteryColor;
    for(const v of [100,75,50,25,0])ctx.fillText(v+'%',right+6,ySoc(v)+4);
    ctx.fillStyle='#f4f6f7';
    const reserve=lastLive?.battery_reserve_percent;
    if(validSoc(reserve)){
        ctx.save();ctx.strokeStyle=batteryColor;ctx.globalAlpha=.6;ctx.lineWidth=1.5;ctx.setLineDash([2,4]);
        ctx.beginPath();ctx.moveTo(45,ySoc(reserve));ctx.lineTo(right,ySoc(reserve));ctx.stroke();ctx.restore();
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
            const hour=wallTime(t).getUTCHours();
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
    ctx.lineWidth=2;
    for(const s of series){
        ctx.strokeStyle=s.color;ctx.fillStyle=s.color;
        drawSeries(ctx,points,s.value,validPower,s.current,t1,x,y);
    }
    if(hasSoc){
        ctx.strokeStyle=batteryColor;ctx.fillStyle=batteryColor;
        drawSeries(ctx,points,b=>b.soc,validSoc,liveSoc,t1,x,ySoc);
    }
    if(mode!=='daily'||!(Math.abs(lastLive?.battery_w)>50))return;
    let target;
    if(lastLive.battery_w>0){
        const loads=points.filter(b=>b.time>=t1-300000&&validPower(b.load)).map(b=>b.load);
        if(validPower(site?.load_w))loads.push(site.load_w);
        if(validSoc(reserve)&&liveSoc>reserve)target=predictSoc(liveSoc,reserve,batteryCapacityWh,
            loads.reduce((sum,v)=>sum+v,0)/loads.length,t1,end);
    }else{
        // Grid charging is steady, so use its present rate; solar varies, so average what the home leaves over.
        let chargeW=-lastLive.battery_w;
        if(!(site?.grid_w>100)){
            let energy=0,seconds=0;
            for(const b of points){
                const solar=series[0].value(b);
                if(b.time<t1-900000||!validPower(solar)||!validPower(b.load))continue;
                energy+=(solar-b.load)*b.interval;seconds+=b.interval;
            }
            chargeW=energy/seconds;
        }
        target=predictSoc(liveSoc,100,batteryCapacityWh,chargeW,t1,end);
    }
    if(target){
        ctx.save();ctx.strokeStyle=batteryColor;ctx.setLineDash([2,4]);
        ctx.beginPath();ctx.moveTo(x(t1),ySoc(liveSoc));ctx.lineTo(x(target.time),ySoc(target.soc));
        ctx.stroke();ctx.restore();
    }
}
// Where the battery will be if this power keeps moving it towards the limit, stopping there or at the end of chart.
function predictSoc(soc,limit,capacityWh,watts,now,end){
    if(![soc,limit,capacityWh,watts].every(Number.isFinite)||!(soc!==limit&&capacityWh>0&&watts>0))return null;
    const reached=now+Math.abs(limit-soc)/100*capacityWh/watts*3600000,time=Math.min(reached,end);
    return {time,soc:soc+(limit-soc)*(time-now)/(reached-now)};
}
async function getApi(path,timeout=10000){const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),timeout);try{let response;try{response=await fetch(path,{signal:controller.signal})}catch{throw Error(path+(controller.signal.aborted?': request timed out':': unable to reach the dashboard API'))}if(!response.ok)throw Error(path+': HTTP '+response.status);try{return await response.json()}catch{throw Error(path+(controller.signal.aborted?': request timed out':': invalid JSON response'))}}finally{clearTimeout(timer)}}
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
        const previousReserve=lastLive?.battery_reserve_percent;
        live(d);lastLive=d;renderBatteryTime();
        if(d.battery_present&&(firstLive||batterySource(d)!==previousBatterySource)){
            batteryInventoryUnavailable('Loading batteries…');updateBatteryInventory();
        }
        if((firstLive||d.battery_reserve_percent!==previousReserve) && lastHistory)chart(lastHistory);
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

let editing=null,configured=[],editSequence=0;
const gatewayTypes={iq_gateway:'IQ Gateway',system_controller:'System Controller',envoy_s:'Envoy-S'};
function showSettings(){
    const open=location.hash==='#settings';
    document.body.classList.toggle('settings-open',open);el('settings-view').hidden=!open;
    el('settings-open').setAttribute('aria-expanded',String(open));
    if(!open){el('gateway-dialog').close();return}
    el('controllers-message').textContent='';el('chart-settings-message').textContent='';
    loadGateways().catch(()=>{});loadChartSettings().then(changed=>{if(changed)updateHistory();fitSettings()});
    fitSettings();
}
// The settings page and controller dialog never scroll: shrink them when the window is too small.
function fitContent(view){
    const content=view.firstElementChild;
    let scale=1;content.style.zoom='';
    for(let pass=0;pass<4&&view.scrollHeight>view.clientHeight+1;pass++){
        scale*=view.clientHeight/view.scrollHeight;content.style.zoom=String(scale);
    }
}
function fitSettings(){
    if(!el('settings-view').hidden)fitContent(el('settings-view'));
    if(el('gateway-dialog').open)fitContent(el('gateway-dialog'));
}
el('settings-open').addEventListener('click',()=>{location.hash=location.hash==='#settings'?'':'settings'});
el('settings-close').addEventListener('click',()=>{location.hash=''});
window.addEventListener('hashchange',showSettings);
// Opens the dialog to edit the given controller, or to add one when there is none.
async function openGatewayDialog(g){
    const sequence=++editSequence;
    editing=g?g.id:null;el('gateway-form').reset();el('setup-message').textContent='';
    el('gateway-dialog-title').textContent=g?'Edit controller':'Add controller';
    el('gateway-delete').hidden=!g;el('gateway-delete').disabled=false;
    el('gateway-meter').checked=g?g.site_meter:configured.length===0;
    const token=el('gateway-token');
    token.required=!g;token.disabled=!!g;token.placeholder=g?'Loading token...':'Paste the API token';
    el('gateway-save').disabled=!!g;
    if(g){
        el('gateway-id').value=g.id;el('gateway-host').value=g.host;el('gateway-type').value=g.type;
        el('gateway-tls').checked=g.verify_tls;
    }
    el('gateway-dialog').showModal();
    fitSettings();
    el(g?'gateway-host':'gateway-id').focus();    if(!g)return;
    try{
        const value=await gatewayToken(g.id);
        if(sequence===editSequence)token.value=value;
    }catch(error){
        if(sequence===editSequence)el('setup-message').textContent='Unable to load API token: '+error.message;
    }finally{
        if(sequence===editSequence){
            token.disabled=false;el('gateway-save').disabled=false;
            token.placeholder='Leave blank to keep the current token';
        }
    }
}
async function gatewayToken(id){
    const data=await setupRequest('/api/gateways/'+encodeURIComponent(id)+'/token');
    if(typeof data?.token!=='string')throw Error('Invalid API token response');
    return data.token;
}
el('gateway-delete').addEventListener('click',async()=>{
    const id=editing,button=el('gateway-delete'),sequence=editSequence;
    if(!id||!confirm('Delete controller '+id+'?'))return;
    button.disabled=true;
    try{await setupRequest('/api/gateways/'+encodeURIComponent(id),{method:'DELETE'})}
    catch(error){
        if(sequence===editSequence){el('setup-message').textContent='Unable to delete controller: '+error.message;button.disabled=false}
        return;
    }
    if(sequence===editSequence)el('gateway-dialog').close();
    el('controllers-message').textContent='Controller deleted.';
    updateLive();updateHistory();loadEnergy();loadTariff();loadBilling();loadGateways().catch(()=>{});
});
el('gateway-add').addEventListener('click',()=>openGatewayDialog(null));
el('gateway-cancel').addEventListener('click',()=>el('gateway-dialog').close());
el('gateway-dialog').addEventListener('close',()=>{if(!el('gateway-dialog').open)editSequence++});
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
        const items=configured.map(g=>{
            const make=(tag,className,text='')=>{const node=document.createElement(tag);node.className=className;node.textContent=text;return node};
            const li=make('li',''),edit=make('button','','Edit');
            edit.type='button';edit.setAttribute('aria-label','Edit '+g.id);
            edit.addEventListener('click',()=>openGatewayDialog(g));
            li.append(make('strong','',g.id),make('span','',gatewayTypes[g.type]||g.type),make('span','',g.host),edit);
            return li;
        });
        if(!items.length){
            const li=document.createElement('li');li.className='empty';li.textContent='No controllers connected yet.';items.push(li);
        }
        el('gateway-list').replaceChildren(...items);
        fitSettings();
    }catch(error){el('controllers-message').textContent='Unable to load controller settings: '+error.message;fitSettings();throw error}
}
el('gateway-form').addEventListener('submit',async event=>{
    event.preventDefault();const button=el('gateway-save');button.disabled=true;el('setup-message').textContent='Saving...';
    // Pasted tokens often pick up line breaks, which the gateway token never contains.
    const data={id:el('gateway-id').value.trim(),host:el('gateway-host').value.trim(),token:el('gateway-token').value.replace(/\s+/g,''),
        type:el('gateway-type').value,site_meter:el('gateway-meter').checked,verify_tls:el('gateway-tls').checked};
    const sequence=editSequence;
    try{
        await setupRequest(editing?'/api/gateways/'+encodeURIComponent(editing):'/api/gateways',
            {method:editing?'PUT':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
    }catch(error){
        if(sequence===editSequence){el('setup-message').textContent='Unable to save controller: '+error.message;button.disabled=false;fitSettings()}
        return;
    }
    if(sequence===editSequence)el('gateway-dialog').close();
    el('controllers-message').textContent='Controller saved. Checking connection...';
    updateLive();updateHistory();loadEnergy();loadTariff();loadBilling();loadGateways().catch(()=>{});
});
function setChartRange(hours){
    if(chartHours!==hours){lastHistory=null;clearStatistics()}
    chartHours=hours;el('chart-range').value=String(hours);
    const label=hours===168?'7 days':hours===1?'1 hour':hours+' hours';
    el('statistics-range').textContent='Last '+label+' · interval averages';
    el('statistics-range').title='Based on recorded interval averages; missing data is excluded.';
}
let chartAutoCycle=false,chartCycleSeconds=10,chartCycleTimer=null,chartSmoothing=false;
function validChartSettings(settings){
    return settings&&[1,6,12,24,48,168].includes(settings.chart_range_hours)&&
        typeof settings.chart_auto_cycle==='boolean'&&Number.isInteger(settings.chart_cycle_seconds)&&
        typeof settings.chart_smoothing==='boolean'&&
        [1,2,3].includes(settings.billing_months)&&Number.isInteger(settings.billing_day)&&
        Number.isInteger(settings.billing_month)&&Number.isFinite(settings.feed_in_rate)&&
        typeof settings.timezone==='string'&&typeof settings.auto_dst==='boolean'&&
        settings.chart_cycle_seconds>=1&&settings.chart_cycle_seconds<=3600&&
        [.2,.5,1].includes(settings.phase_increment_kw);
}
function resetChartCycle(){
    clearInterval(chartCycleTimer);
    chartCycleTimer=chartAutoCycle?setInterval(()=>{
        setChartMode(chartMode==='detail'?'daily':'detail',false);
    },chartCycleSeconds*1000):null;
}
function setAutoCycle(enabled,seconds){
    chartAutoCycle=enabled;chartCycleSeconds=seconds;
    el('chart-auto-cycle').checked=enabled;el('chart-auto-switch').setAttribute('aria-pressed',String(enabled));
    resetChartCycle();
}
function setSmoothing(enabled){
    el('chart-smoothing').checked=enabled;
    if(chartSmoothing===enabled)return;
    chartSmoothing=enabled;
    if(lastHistory)chart(lastHistory);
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
        applyChartSettings(settings);
        return changed;
    }catch(error){
        el('chart-warning').textContent='Unable to load display settings: '+error.message;
        el('chart-warning').hidden=false;
        el('chart-settings-message').textContent=el('chart-warning').textContent;
        return false;
    }
}
function addZoneOption(parent,value,label){
    const option=document.createElement('option');
    option.value=value;option.textContent=label;parent.append(option);
}
function fillTimeZones(){
    const select=el('time-zone'),regions=new Map();
    select.options[0].textContent='Automatic (this device: '+deviceZone+')';
    addZoneOption(select,'UTC','UTC');
    for(const zone of Intl.supportedValuesOf('timeZone')){
        const [region,...city]=zone.split('/');
        if(!city.length)continue;
        if(!regions.has(region)){
            const group=document.createElement('optgroup');group.label=region;
            regions.set(region,group);select.append(group);
        }
        addZoneOption(regions.get(region),zone,city.join(' / ').replaceAll('_',' '));
    }
}
fillTimeZones();
for(let day=1;day<=31;day++)addZoneOption(el('billing-day'),day,day);
for(let month=0;month<12;month++)
    addZoneOption(el('billing-month'),month+1,new Date(Date.UTC(2000,month)).toLocaleDateString([],{month:'long',timeZone:'UTC'}));
let billingKey='';
function applyBillingSettings(settings){
    el('billing-months').value=settings.billing_months;el('billing-day').value=settings.billing_day;
    el('billing-month').value=settings.billing_month;
    feedInRate=settings.feed_in_rate;showFeedInRate();
    const key=[settings.billing_months,settings.billing_day,settings.billing_month,settings.feed_in_rate,
        settings.timezone,settings.auto_dst].join();
    if(key!==billingKey){billingKey=key;loadTariff();loadBilling()}
}
function applyTimeSettings(zone,dst){
    // A saved zone may be an alias this browser does not list.
    if(![...el('time-zone').options].some(option=>option.value===zone))addZoneOption(el('time-zone'),zone,zone);
    el('time-zone').value=zone;el('auto-dst').checked=dst;
    if(zone===timeZone&&dst===autoDst)return;
    setTimeZone(zone,dst);
    if(lastHistory)chart(lastHistory);
    loadTariff();
}
function applyChartSettings(settings){
    applyTimeSettings(settings.timezone,settings.auto_dst);
    applyBillingSettings(settings);
    setChartRange(settings.chart_range_hours);
    el('chart-cycle-seconds').value=String(settings.chart_cycle_seconds);
    document.querySelector(`[name="phase-increment"][value="${settings.phase_increment_kw}"]`).checked=true;
    setAutoCycle(settings.chart_auto_cycle,settings.chart_cycle_seconds);
    setSmoothing(settings.chart_smoothing);
    el('chart-warning').hidden=true;
}
// Each control saves only its own setting; saves are queued so they apply in order.
let settingsSave=Promise.resolve();
el('chart-settings-form').addEventListener('submit',event=>event.preventDefault());
el('chart-settings-form').addEventListener('change',event=>{
    const input=event.target,message=el('chart-settings-message');
    if(!input.checkValidity()){message.textContent='Not saved: '+input.validationMessage;return}
    const change=input.name==='phase-increment'?{phase_increment_kw:Number(input.value)}:
        {'chart-range':{chart_range_hours:Number(input.value)},
            'chart-auto-cycle':{chart_auto_cycle:input.checked},
            'chart-cycle-seconds':{chart_cycle_seconds:Number(input.value)},
            'chart-smoothing':{chart_smoothing:input.checked},
            'time-zone':{timezone:input.value},
            'auto-dst':{auto_dst:input.checked},
            'billing-months':{billing_months:Number(input.value)},
            'billing-day':{billing_day:Number(input.value)},
            'billing-month':{billing_month:Number(input.value)},
            'feed-in-rate':{feed_in_rate:Number(input.value)}}[input.id];
    message.textContent='Saving...';
    settingsSave=settingsSave.then(async()=>{
        try{
            const settings=await setupRequest('/api/settings',{method:'PUT',headers:{'Content-Type':'application/json'},
                body:JSON.stringify(change)});
            if(!validChartSettings(settings))throw Error('Invalid chart settings response');
            applyChartSettings(settings);message.textContent='Saved.';updateHistory();updateLive();
        }catch(error){
            await loadChartSettings();message.textContent='Unable to save display settings: '+error.message;
        }
    });
});
el('chart-auto-switch').addEventListener('click',async()=>{
    const button=el('chart-auto-switch');button.disabled=true;
    try{
        const settings=await setupRequest('/api/settings',{method:'PUT',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({chart_auto_cycle:!chartAutoCycle})});
        if(!validChartSettings(settings))throw Error('Invalid chart settings response');
        setAutoCycle(settings.chart_auto_cycle,settings.chart_cycle_seconds);el('chart-warning').hidden=true;
    }catch(error){
        el('chart-warning').textContent='Unable to save auto-switch: '+error.message;
        el('chart-warning').hidden=false;
    }finally{button.disabled=false}
});
for(const [id,mode] of [['chart-detail','detail'],['chart-daily-button','daily']])
    el(id).addEventListener('click',()=>setChartMode(mode));
const batteryProfiles={'self-consumption':'Self-Consumption',savings:'Savings',savings_mode:'Savings',
    economy:'Savings',backup:'Full Backup',backup_only:'Full Backup',fullbackup:'Full Backup'};
function renderAdditionalSummary(data){
    el('battery-profile').textContent=batteryProfiles[data?.battery_profile]??data?.battery_profile??'Unavailable';
    el('grid-profile').textContent=data?.grid_profile?'Grid profile: '+data.grid_profile:'';
    const fields=[['produced-seven-days','produced_seven_days_wh'],['consumed-seven-days','consumed_seven_days_wh']];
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
        const data=await getApi('/api/energy-summary',120000);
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
loadChartSettings().finally(()=>updateHistory());
showSettings();
updateLive();
loadEnergy();
loadTariff();
// Hidden tabs stop asking, which lets the server slow its gateway polling.
for(const [task,delay] of [[updateLive,5000],[loadTariff,60000],[updateBatteryInventory,60000],[updateHistory,60000],[loadEnergy,300000],[loadBilling,300000]])
    setInterval(()=>{if(!document.hidden)task()},delay);
document.addEventListener('visibilitychange',()=>{
    if(!document.hidden)for(const task of [updateLive,loadTariff,updateBatteryInventory,updateHistory,loadEnergy,loadBilling])task();
});
window.addEventListener('resize',()=>{fitDashboard();applyPanelMode();fitSettings()});
