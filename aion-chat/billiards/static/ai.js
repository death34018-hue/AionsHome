(function(root,factory){const api=factory(root.Billiards?.Physics||(typeof require==='function'?require('./physics.js'):null),root.Billiards?.Rules||(typeof require==='function'?require('./rules.js'):null));if(typeof module==='object')module.exports=api;else(root.Billiards??={}).AI=api;})(globalThis,function(P,R){
  'use strict';
  const defaults={low:50,medium:80,high:95},budgets={low:12,medium:36,high:72};
  const CUSHION=0.82;
  const yieldTurn=()=>new Promise(resolve=>setTimeout(resolve,0));

  function clearPath(balls,a,z,ignore=[]){
    const dx=z.x-a.x,dy=z.y-a.y,len=Math.hypot(dx,dy);
    if(len<1e-7)return false;
    return !balls.some(b=>!b.pocketed&&!ignore.includes(b.id)&&(()=>{
      const t=((b.x-a.x)*dx+(b.y-a.y)*dy)/(len*len);
      return t>0&&t<1&&Math.hypot(b.x-a.x-t*dx,b.y-a.y-t*dy)<2*P.R+.002;
    })());
  }

  function inBounds(pt){
    return pt.x>=P.R&&pt.x<=P.W-P.R&&pt.y>=P.R&&pt.y<=P.H-P.R;
  }

  function pocketTarget(pi){
    const p=P.pockets[pi];
    if(pi===1||pi===4)return{x:p.x,y:p.y===0?0.004:P.H-0.004};
    return{x:p.x===0?0.022:P.W-0.022,y:p.y===0?0.022:P.H-0.022};
  }

  function mirrorTarget(pt,rail){
    if(rail==='top')return{x:pt.x,y:P.R-(pt.y-P.R)/CUSHION};
    if(rail==='bottom')return{x:pt.x,y:(P.H-P.R)+((P.H-P.R)-pt.y)/CUSHION};
    if(rail==='left')return{x:P.R-(pt.x-P.R)/CUSHION,y:pt.y};
    return{x:(P.W-P.R)+((P.W-P.R)-pt.x)/CUSHION,y:pt.y};
  }

  function shotPowers(q,d,dot,level){
    const vObj=Math.sqrt(2*P.FRICTION*d+0.64);
    const vImpact=vObj/Math.max(0.28,dot);
    const vStart=Math.sqrt(vImpact*vImpact+2*P.FRICTION*q);
    const pSoft=Math.max(14,Math.min(44,Math.round((vStart-0.22)/7.78*100)));
    const pMed=Math.min(54,Math.max(pSoft+10,Math.round(pSoft*1.45)));
    const out=[pSoft,pMed];
    if(level!=='low'&&(q+d>1.3||dot<0.55))out.push(Math.min(62,pMed+12));
    return out;
  }

  function pots(s,difficulty){
    const cue=s.balls.find(b=>b.id===0&&!b.pocketed),targets=R.legalTargets(s),candidates=[];
    if(!cue)return candidates;
    for(const id of targets){
      const obj=s.balls.find(b=>b.id===id);
      for(let pi=0;pi<6;pi++){
        const p=pocketTarget(pi),dx=p.x-obj.x,dy=p.y-obj.y,d=Math.hypot(dx,dy);
        if(d<.03)continue;
        const ghost={x:obj.x-dx/d*2*P.R,y:obj.y-dy/d*2*P.R},gx=ghost.x-cue.x,gy=ghost.y-cue.y,q=Math.hypot(gx,gy);
        if(q<1e-6)continue;
        const dot=(gx*dx+gy*dy)/(q*d);
        if(!inBounds(ghost)||dot<.18)continue;
        if(!clearPath(s.balls,cue,ghost,[0,id])||!clearPath(s.balls,obj,p,[id,0]))continue;
        const cost=d+q*.6+(1-dot)*2.2,angle=Math.atan2(gy,gx);
        for(const power of shotPowers(q,d,dot,difficulty))candidates.push({angle,power,call:{ballId:id,pocketId:pi},cost,kind:'direct'});
      }
      if(difficulty==='high'){
        const bankRails=[obj.y<P.H/2?'bottom':'top',obj.x<P.W/2?'right':'left'];
        for(let pi=0;pi<6;pi++){
          const p=pocketTarget(pi);
          for(const rail of bankRails){
            const reflect=mirrorTarget(p,rail),dx=reflect.x-obj.x,dy=reflect.y-obj.y,d=Math.hypot(dx,dy);
            if(d<.05)continue;
            const ghost={x:obj.x-dx/d*2*P.R,y:obj.y-dy/d*2*P.R},gx=ghost.x-cue.x,gy=ghost.y-cue.y,q=Math.hypot(gx,gy);
            if(q<1e-6)continue;
            const dot=(gx*dx+gy*dy)/(q*d);
            if(!inBounds(ghost)||dot<.25)continue;
            if(clearPath(s.balls,cue,ghost,[0,id]))candidates.push({angle:Math.atan2(gy,gx),power:38,call:{ballId:id,pocketId:pi},cost:d+2.5,kind:'bank'});
          }
        }
      }
    }
    return candidates.sort((a,b)=>a.cost-b.cost);
  }

  function safeties(s,difficulty){
    const cue=s.balls.find(b=>b.id===0&&!b.pocketed),out=[];
    if(!cue)return out;
    for(const id of R.legalTargets(s)){
      const b=s.balls.find(b=>b.id===id),dx=b.x-cue.x,dy=b.y-cue.y,dist=Math.hypot(dx,dy);
      if(dist<1e-6)continue;
      const angle=Math.atan2(dy,dx);
      for(const power of [16,30])out.push({angle,power,call:{safety:true},cost:10,kind:'safety'});
      const directClear=clearPath(s.balls,cue,b,[0,id]);
      if(!directClear||difficulty!=='low'){
        const nx=-dy/dist,ny=dx/dist,offset=0.55*2*P.R;
        for(const sign of [-1,1]){
          const aimPt={x:b.x+nx*offset*sign,y:b.y+ny*offset*sign};
          if(inBounds(aimPt))out.push({angle:Math.atan2(aimPt.y-cue.y,aimPt.x-cue.x),power:22,call:{safety:true},cost:10.5,kind:'safety'});
        }
      }
      if(difficulty!=='low'){
        for(const rail of ['top','bottom','left','right']){
          const m=mirrorTarget(b,rail);
          out.push({angle:Math.atan2(m.y-cue.y,m.x-cue.x),power:34,call:{safety:true},cost:12,kind:'safety'});
        }
      }
    }
    return out;
  }

  function combinations(s){
    const cue=s.balls.find(b=>b.id===0&&!b.pocketed),out=[];
    if(!cue)return out;
    const targets=R.legalTargets(s);
    for(const callId of targets)for(const firstId of targets){
      if(callId===firstId||callId===8)continue;
      const obj=s.balls.find(b=>b.id===callId),first=s.balls.find(b=>b.id===firstId);
      for(let pi=0;pi<6;pi++){
        const p=pocketTarget(pi),dx=p.x-obj.x,dy=p.y-obj.y,d=Math.hypot(dx,dy);
        if(d<.03)continue;
        const contact={x:obj.x-dx/d*2*P.R,y:obj.y-dy/d*2*P.R},sx=contact.x-first.x,sy=contact.y-first.y,sd=Math.hypot(sx,sy);
        if(sd<.01)continue;
        const ghost={x:first.x-sx/sd*2*P.R,y:first.y-sy/sd*2*P.R},gx=ghost.x-cue.x,gy=ghost.y-cue.y,q=Math.hypot(gx,gy);
        if(q<1e-6||!inBounds(ghost))continue;
        const dot1=(gx*sx+gy*sy)/(q*sd),dot2=(sx*dx+sy*dy)/(sd*d);
        if(dot1<.2||dot2<.2)continue;
        if(clearPath(s.balls,cue,ghost,[0,firstId])&&clearPath(s.balls,first,contact,[firstId,callId])&&clearPath(s.balls,obj,p,[callId,0])){
          out.push({angle:Math.atan2(gy,gx),power:36,call:{ballId:callId,pocketId:pi},cost:4+d+sd,kind:'combo'});
        }
      }
    }
    return out.sort((a,b)=>a.cost-b.cost);
  }

  function eightNearSegment(balls,a,b){
    const b8=balls.find(o=>o.id===8&&!o.pocketed);
    if(!b8)return false;
    const dx=b.x-a.x,dy=b.y-a.y,len2=dx*dx+dy*dy;
    if(len2<1e-8)return false;
    const t=Math.max(0,Math.min(1,((b8.x-a.x)*dx+(b8.y-a.y)*dy)/len2));
    return Math.hypot(b8.x-a.x-t*dx,b8.y-a.y-t*dy)<0.16;
  }

  function choosePlacement(s,level){
    const spot=R.spotCandidates(s);
    if(spot.length)return{type:'spot',ballId:spot[0]};
    if(s.placement==='any'){
      const candidates=[];
      for(const id of R.legalTargets(s)){
        const obj=s.balls.find(b=>b.id===id);
        for(let pi=0;pi<6;pi++){
          const target=pocketTarget(pi),dx=target.x-obj.x,dy=target.y-obj.y,d=Math.hypot(dx,dy);
          if(d<.03||!clearPath(s.balls,obj,target,[id,0]))continue;
          for(const distBehind of [0.22,0.16,0.30,0.12]){
            const x=obj.x-dx/d*distBehind,y=obj.y-dy/d*distBehind;
            if(!R.validatePlacement(s,x,y).ok||!clearPath(s.balls,{x,y},obj,[0,id]))continue;
            const riskPenalty=id!==8&&eightNearSegment(s.balls,obj,target)?0.6:0;
            candidates.push({id,pi,x,y,distBehind,d,angle:Math.atan2(dy,dx),score:d+distBehind*0.4+riskPenalty});
            break;
          }
        }
      }
      candidates.sort((a,b)=>a.score-b.score);
      for(const c of candidates.slice(0,4)){
        const testState=structuredClone(s);
        Object.assign(testState.balls.find(b=>b.id===0),{x:c.x,y:c.y});
        testState.phase='aim';
        const power=shotPowers(c.distBehind,c.d,1,level)[0];
        const shot={angle:c.angle,power,call:{ballId:c.id,pocketId:c.pi}};
        const sim=P.simulateShot(testState.balls,shot);
        const n=R.applyShot(testState,shot,sim);
        if(!n.error&&!n.lastShot?.foul&&!(n.result&&n.result.winner!==s.turn)&&(n.turn===s.turn||n.result?.winner===s.turn)){
          return{type:'place',x:c.x,y:c.y};
        }
      }
      if(candidates.length)return{type:'place',x:candidates[0].x,y:candidates[0].y};
    }
    if(s.placement==='head'&&!s.isBreak){
      const candidates=[];
      for(const id of R.legalTargets(s)){
        const obj=s.balls.find(b=>b.id===id);
        if(obj.x<P.HEAD)continue;
        for(let pi=0;pi<6;pi++){
          const target=pocketTarget(pi),dx=target.x-obj.x,dy=target.y-obj.y,d=Math.hypot(dx,dy);
          if(d<.03||!clearPath(s.balls,obj,target,[id,0]))continue;
          const ghost={x:obj.x-dx/d*2*P.R,y:obj.y-dy/d*2*P.R};
          if(dx/d<=0.15)continue;
          for(const xRatio of [0.85,0.65,0.45]){
            const x=P.HEAD*xRatio,scale=(ghost.x-x)/(dx/d);
            if(scale<=0.05)continue;
            const y=ghost.y-dy/d*scale;
            if(R.validatePlacement(s,x,y).ok&&clearPath(s.balls,{x,y},ghost,[0,id])){
              candidates.push({x,y,score:d+scale*0.6});
              break;
            }
          }
        }
      }
      candidates.sort((a,b)=>a.score-b.score);
      if(candidates.length)return{type:'place',x:candidates[0].x,y:candidates[0].y};
    }
    for(const [x,y]of[[P.HEAD*.6,P.H/2],[P.HEAD*.5,P.H*.7],[P.HEAD*.5,P.H*.3]])if(R.validatePlacement(s,x,y).ok)return{type:'place',x,y};
    for(let x=P.R+.02;x<(s.placement==='head'?P.HEAD:P.W)-P.R;x+=.065)for(let y=P.R+.02;y<P.H-P.R;y+=.065)if(R.validatePlacement(s,x,y).ok)return{type:'place',x,y};
    return null;
  }

  function countDirectLines(state){
    const cue=state.balls.find(b=>b.id===0&&!b.pocketed);
    if(!cue)return{count:0,bestCost:Infinity};
    let count=0,bestCost=Infinity;
    for(const id of R.legalTargets(state)){
      const obj=state.balls.find(b=>b.id===id);
      for(let pi=0;pi<6;pi++){
        const p=pocketTarget(pi),dx=p.x-obj.x,dy=p.y-obj.y,d=Math.hypot(dx,dy);
        if(d<.03)continue;
        const ghost={x:obj.x-dx/d*2*P.R,y:obj.y-dy/d*2*P.R},gx=ghost.x-cue.x,gy=ghost.y-cue.y,q=Math.hypot(gx,gy);
        if(q<1e-6)continue;
        const dot=(gx*dx+gy*dy)/(q*d);
        if(!inBounds(ghost)||dot<.18)continue;
        if(!clearPath(state.balls,cue,ghost,[0,id])||!clearPath(state.balls,obj,p,[id,0]))continue;
        count++;
        const cost=d+q*.6+(1-dot)*2.2;
        if(cost<bestCost)bestCost=cost;
      }
    }
    return{count,bestCost};
  }

  function scoreOutcome(s,candidate,sim,n,level,includeLookahead){
    const won=n.result?.winner===s.turn;
    const lost=Boolean(n.result&&n.result.winner!==s.turn);
    const foul=Boolean(n.lastShot?.foul);
    const made=!foul&&!lost&&(won||n.turn===s.turn);
    const isPotAttempt=Boolean(candidate.call&&!candidate.call.safety);
    const hitCalled=isPotAttempt&&(n.lastShot?.pocketEvents||[]).some(e=>e.ballId===candidate.call.ballId&&e.pocketId===candidate.call.pocketId);

    let score=won?(hitCalled||!isPotAttempt?10000:2200):lost?-10000:foul?-650:made?(!isPotAttempt||hitCalled?260:80):0;

    const myGroup=n.groups[s.turn]||s.groups[s.turn];
    if(myGroup){
      let ownPots=0,oppPots=0;
      for(const e of sim.events){
        if(e.type!=='pocket')continue;
        const g=R.group(e.ids[0]);
        if(g===myGroup)ownPots++;
        else if(g)oppPots++;
      }
      if(ownPots>1)score+=(ownPots-1)*18;
      if(oppPots>0)score-=oppPots*45;
    }

    score-=candidate.cost*8;
    score-=candidate.power*0.6;
    score-=(candidate.kind==='bank'?25:candidate.kind==='combo'?20:0);

    if(includeLookahead&&level!=='low'&&!n.result&&!foul){
      if(n.turn===s.turn){
        const mine=countDirectLines({...n,phase:'aim',turn:s.turn,placement:null});
        score+=Math.min(mine.count,8)*5+(mine.bestCost<1.5?12:0);
      }else{
        const opp=countDirectLines({...n,phase:'aim',turn:1-s.turn,placement:null});
        score-=Math.min(opp.count,8)*(candidate.call?.safety?12:8)+(opp.bestCost<1.5?14:0);
      }
    }
    return score;
  }

  async function planTurn(state,{difficulty='medium',accuracy=defaults[difficulty],seed=1,cancelled=()=>false}={}){
    if(cancelled()||state.phase==='over'||state.phase==='error')return null;
    const s=structuredClone(state),rng=P.random(seed),level=budgets[difficulty]?difficulty:'medium';
    accuracy=Math.max(0,Math.min(100,Number.isFinite(+accuracy)?+accuracy:defaults[level]));

    if(s.phase==='decision'){
      const ids=s.decision.options.map(o=>o.id),preferred=['spot-head','spot-play','head','rebreak-self','accept','rebreak'];
      return{type:'decision',id:preferred.find(id=>ids.includes(id))||ids[0]};
    }
    if(s.phase==='placement')return choosePlacement(s,level);

    const claim=R.claimable(s);
    if(s.mode!=='casual'&&claim.length&&!s.tempGroup)return{type:'claim',group:claim[0]};

    if(s.isBreak){
      const cue=s.balls.find(b=>b.id===0),apex=s.balls.filter(b=>b.id&&!b.pocketed).sort((a,b)=>a.x-b.x)[0];
      return{type:'shot',shot:{angle:Math.atan2(apex.y-cue.y,apex.x-cue.x)+(rng()*2-1)*4*(1-accuracy/100)*Math.PI/180,power:Math.max(1,Math.min(100,90+(rng()*2-1)*12*(1-accuracy/100))),call:null}};
    }

    const allPots=pots(s,level),safe=safeties(s,level),budget=budgets[level];
    const direct=allPots.filter(c=>c.kind==='direct'),bank=allPots.filter(c=>c.kind==='bank');
    const safeReserve=level==='low'?4:level==='medium'?8:10;
    const extras=level==='high'?[...bank.slice(0,6),...combinations(s).slice(0,6)]:[];
    const keptDirect=direct.slice(0,Math.max(0,budget-safeReserve-(level==='high'&&direct.length<12?8:0)));
    const keptExtras=extras.slice(0,Math.max(0,budget-safeReserve-keptDirect.length));
    const candidates=[...keptDirect,...keptExtras,...safe].slice(0,budget);
    if(!candidates.length)return null;

    const ranked=[];
    for(let i=0;i<candidates.length;i++){
      if(cancelled())return null;
      const candidate=candidates[i],simulation=P.simulateShot(s.balls,candidate),n=R.applyShot(s,candidate,simulation);
      if(n.error)continue;
      ranked.push({shot:candidate,score:scoreOutcome(s,candidate,simulation,n,level,true)});
      if(i%3===2)await yieldTurn();
    }
    if(cancelled()||!ranked.length)return null;
    ranked.sort((a,b)=>b.score-a.score);

    const maxAngleErr=4*(1-accuracy/100)*Math.PI/180,maxPowerErr=12*(1-accuracy/100);
    const probeCount=level==='low'?4:level==='medium'?6:8;
    const checkCount=Math.min(probeCount,ranked.length);
    if(maxAngleErr>1e-5&&checkCount>0){
      const probes=[[-0.65,-0.6],[0.65,0.6],[-0.95,0.4],[0.95,-0.4]];
      const rerank=[];
      let simCounter=0;
      for(let i=0;i<checkCount;i++){
        const entry=ranked[i];
        if(entry.score<=-5000){rerank.push(entry);continue;}
        let probeSum=0,lostProbes=0,foulProbes=0;
        for(const [af,pf]of probes){
          if(cancelled())return null;
          const pShot={angle:entry.shot.angle+af*maxAngleErr,power:Math.max(1,Math.min(100,entry.shot.power+pf*maxPowerErr)),call:entry.shot.call};
          const pSim=P.simulateShot(s.balls,pShot),pNext=R.applyShot(s,pShot,pSim);
          if(pNext.error){probeSum-=1000;foulProbes++;}
          else{
            if(pNext.result&&pNext.result.winner!==s.turn)lostProbes++;
            else if(pNext.lastShot?.foul)foulProbes++;
            probeSum+=scoreOutcome(s,entry.shot,pSim,pNext,level,false);
          }
          if(++simCounter%4===0)await yieldTurn();
        }
        const probeAvg=probeSum/probes.length;
        const catastrophicPenalty=lostProbes*3500+foulProbes*250;
        rerank.push({shot:entry.shot,score:entry.score*0.35+probeAvg*0.65-catastrophicPenalty});
      }
      for(let i=0;i<checkCount;i++)ranked[i]=rerank[i];
      ranked.sort((a,b)=>b.score-a.score);
    }

    const range=Math.max(1,Math.ceil((1-accuracy/100)*Math.min(3,ranked.length)));
    const pool=ranked.slice(0,range).filter(r=>r.score>=ranked[0].score-150);
    const chosen=(pool.length?pool:[ranked[0]]);
    const best=chosen[Math.floor(rng()*chosen.length)].shot;
    const shot={
      angle:best.angle+(rng()*2-1)*4*(1-accuracy/100)*Math.PI/180,
      power:Math.max(1,Math.min(100,best.power+(rng()*2-1)*12*(1-accuracy/100))),
      call:best.call
    };
    return{type:'shot',shot};
  }

  return{planTurn,defaults,budgets,clearPath};
});
