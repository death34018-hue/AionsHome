const test=require('node:test'),assert=require('node:assert/strict'),P=require('../physics.js'),R=require('../rules.js'),AI=require('../ai.js');
function easy(){const s=R.newGame(17,0,'strict');s.phase='aim';s.isBreak=false;s.placement=null;s.groups=['solids','stripes'];s.balls.forEach(b=>b.pocketed=true);for(const [id,x,y]of[[0,P.W/2,.8],[1,P.W/2,.3],[8,2.25,.85],[9,2,.9]])Object.assign(s.balls.find(b=>b.id===id),{x,y,pocketed:false});return s;}
test('all difficulty levels produce a legal called pot using shared physics',async()=>{for(const difficulty of ['low','medium','high']){const s=easy(),a=await AI.planTurn(s,{difficulty,accuracy:100,seed:4});assert.equal(a.type,'shot');assert.equal(R.validateCall(s,a.shot.call).ok,true);const sim=P.simulateShot(s.balls,a.shot),n=R.applyShot(s,a.shot,sim);assert.equal(n.turn,0);assert.equal(n.lastShot.foul,null);assert.equal(n.balls.find(b=>b.id===1).pocketed,true);}});
test('planner actually calls the same simulator and leaves source state untouched',async()=>{const s=easy(),copy=structuredClone(s),original=P.simulateShot;let count=0;P.simulateShot=(...args)=>{count++;return original(...args);};try{await AI.planTurn(s,{difficulty:'medium',accuracy:80,seed:9});assert.ok(count>0);assert.deepEqual(s,copy);}finally{P.simulateShot=original;}});
test('seeded planning is reproducible; visible accuracy only changes pre-shot action',async()=>{const s=easy(),config={difficulty:'low',accuracy:50,seed:15};assert.deepEqual(await AI.planTurn(s,config),await AI.planTurn(s,config));const a=await AI.planTurn(s,{...config,accuracy:100}),b=await AI.planTurn(s,{...config,accuracy:0});assert.notDeepEqual(a.shot,b.shot);assert.equal(P.W,2.54);assert.equal(P.R,.028575);});
test('blocked pot candidates fall back to a finite legal contact/safety attempt',async()=>{const s=easy();Object.assign(s.balls.find(b=>b.id===9),{x:P.W/2,y:.55});const a=await AI.planTurn(s,{difficulty:'low',accuracy:100,seed:4});assert.equal(a.type,'shot');assert.ok(Number.isFinite(a.shot.angle));assert.equal(R.validateCall(s,a.shot.call).ok,true);});
test('AI respects restricted placement, break decisions and cancellation',async()=>{let s=R.newGame(4,1),a=await AI.planTurn(s,{difficulty:'high',accuracy:95,seed:1});assert.equal(a.type,'place');assert.equal(R.validatePlacement(s,a.x,a.y).ok,true);s.phase='decision';s.decision={options:[{id:'spot-head'},{id:'rebreak'}]};a=await AI.planTurn(s,{difficulty:'medium',accuracy:80,seed:1});assert.equal(a.id,'spot-head');assert.equal(await AI.planTurn(easy(),{difficulty:'high',accuracy:100,seed:1,cancelled:()=>true}),null);});
test('visible accuracy also changes opponent break execution',async()=>{const s=R.newGame(4,1);s.phase='aim';const exact=await AI.planTurn(s,{difficulty:'medium',accuracy:100,seed:8}),loose=await AI.planTurn(s,{difficulty:'medium',accuracy:0,seed:8});assert.notDeepEqual(exact.shot,loose.shot);assert.ok(Math.abs(exact.shot.angle-loose.shot.angle)<=4*Math.PI/180);assert.ok(Math.abs(exact.shot.power-loose.shot.power)<=12);});
test('free-ball placement chooses nearby pocket tap-in instead of cross-table ball',async()=>{
  const s=R.newGame(17,0,'casual');s.phase='placement';s.placement='any';s.isBreak=false;s.groups=['solids','stripes'];
  s.balls.forEach(b=>b.pocketed=true);
  Object.assign(s.balls.find(b=>b.id===0),{x:.6,y:.6,pocketed:false});
  Object.assign(s.balls.find(b=>b.id===1),{x:P.W-.25,y:P.H-.22,pocketed:false});
  Object.assign(s.balls.find(b=>b.id===2),{x:.55,y:P.H-.45,pocketed:false});
  Object.assign(s.balls.find(b=>b.id===8),{x:P.W/2,y:P.H/2,pocketed:false});
  const place=await AI.planTurn(s,{difficulty:'medium',accuracy:80,seed:3});
  assert.equal(place.type,'place');
  assert.ok(Math.hypot(place.x-(P.W-.25),place.y-(P.H-.22))<.35,'expected placement behind near-pocket ball 1');
});
test('easy 8-ball endgame uses controlled power and avoids scratch',async()=>{
  const s=R.newGame(17,0,'casual');s.phase='aim';s.isBreak=false;s.placement=null;s.groups=['solids','stripes'];
  s.balls.forEach(b=>b.pocketed=true);
  Object.assign(s.balls.find(b=>b.id===0),{x:1.68,y:.945,pocketed:false});
  Object.assign(s.balls.find(b=>b.id===8),{x:1.4,y:.35,pocketed:false});
  const a=await AI.planTurn(s,{difficulty:'medium',accuracy:80,seed:5});
  assert.equal(a.type,'shot');
  assert.ok(a.shot.power<45,'expected moderate power rather than blasting 67%');
  const n=R.applyShot(s,a.shot,P.simulateShot(s.balls,a.shot));
  assert.equal(n.lastShot.foul,null);
  assert.equal(n.result?.winner,0);
});
test('noise robustness rejects narrow 8-ball-grazing shot when safe ball exists',async()=>{
  const s=R.newGame(17,0,'casual');s.phase='aim';s.isBreak=false;s.placement=null;s.groups=['solids','stripes'];
  s.balls.forEach(b=>b.pocketed=true);
  Object.assign(s.balls.find(b=>b.id===0),{x:1.27,y:.635,pocketed:false});
  // Ball 1 aims straight into pocket 2 (top-right), but 8-ball sits just off the cue-ball edge so small noise causes an early 8-ball loss.
  Object.assign(s.balls.find(b=>b.id===1),{x:2.0,y:.27,pocketed:false});
  Object.assign(s.balls.find(b=>b.id===8),{x:1.65,y:.445,pocketed:false});
  // Ball 2 has a clean safe line to pocket 3 (bottom-right).
  Object.assign(s.balls.find(b=>b.id===2),{x:2.05,y:1.0,pocketed:false});
  const a=await AI.planTurn(s,{difficulty:'medium',accuracy:80,seed:2});
  assert.equal(a.type,'shot');
  assert.equal(a.shot.call?.ballId,2);
});
test('casual mode prefers intentional pot over opponent-ball-potting fluke',async()=>{
  const s=R.newGame(17,0,'casual');s.phase='aim';s.isBreak=false;s.placement=null;s.groups=['solids','stripes'];
  s.balls.forEach(b=>b.pocketed=true);
  Object.assign(s.balls.find(b=>b.id===0),{x:.8,y:.5,pocketed:false});
  // Ball 1 straight toward pocket 1, with opponent ball 9 sitting near pocket 0 where a stray carom could drop it.
  Object.assign(s.balls.find(b=>b.id===1),{x:P.W/2,y:.22,pocketed:false});
  Object.assign(s.balls.find(b=>b.id===2),{x:.55,y:.28,pocketed:false});
  Object.assign(s.balls.find(b=>b.id===9),{x:.08,y:.08,pocketed:false});
  const a=await AI.planTurn(s,{difficulty:'high',accuracy:95,seed:7});
  assert.equal(a.type,'shot');
  assert.equal(a.shot.call?.ballId,1);
  const n=R.applyShot(s,a.shot,P.simulateShot(s.balls,a.shot));
  assert.equal(n.lastShot.foul,null);
  assert.equal(n.turn,0);
  assert.equal(n.balls.find(b=>b.id===9).pocketed,false);
});
