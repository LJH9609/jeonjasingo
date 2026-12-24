import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, writeFile, readFile, rm, access } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createHash } from "node:crypto";
import { validationRows, assertPending, assertNotSubmitted, classifyResult, compareFiling, compareOwner, COMPARE_STEP, VALIDATION_PATH, RESULT_PATH } from "../wetax/workflow.mjs";
import { run } from "../wetax/runtime.mjs";

const valid = () => ({title:"신고서식 검증이 완료되었습니다.", submitVisible:true, errorVisible:false,
  rows:[["1", "가상시", "가상인", "2026", "2026-11-30", "1,000"]], marker:"", pathname:VALIDATION_PATH});

test("검증 오류·빈 목록·여러 건·구조 변경은 제출 목록으로 쓰지 않는다", () => {
  assert.equal(validationRows(valid())[0].payable, 1000);
  for (const change of [{title:"신고서식 검증결과 오류가 발생했습니다."}, {rows:[]},
    {rows:[valid().rows[0],valid().rows[0]]}, {submitVisible:false}, {errorVisible:true},
    {rows:[["1", "가상시", "가상인", "2026", "2026-11-30", "미확인"]]}]) {
    assert.throws(() => validationRows({...valid(),...change}));
  }
});

test("환급·빈칸·못 읽은 칸은 알아볼 수 있는 까닭으로 멈춘다", () => {
  for (const [at, shown, word] of [[5,"-1,000","환급"],[5,"△1,000","환급"],[5,"(1,000)","환급"],[5,"","「납부예정금액」 칸이 비어"],
    [5,"-","「납부예정금액」 칸이 비어"],[5,"1,000원","1,000원"],[2,"","「성명」 칸이 비어"],[3,"2026년","귀속연도"],[4,"","「납기일」 칸이 비어"]]) {
    const cells=[...valid().rows[0]];
    cells[at]=shown;
    assert.throws(() => validationRows({...valid(),rows:[cells]}), error => error.message.includes(word) && !error.message.includes("구조"), `${at} ${shown}`);
  }
  assert.throws(() => validationRows({...valid(),rows:[["2",...valid().rows[0].slice(1)]]}), /구조/);
});

test("화면의 전체 건수나 다음 쪽 번호가 한 건보다 많다고 하면 한 줄이어도 멈춘다", () => {
  assert.equal(validationRows({...valid(),total:1,morePages:false}).length,1);
  for (const more of [{total:2},{morePages:true}]) assert.throws(() => validationRows({...valid(),...more}), /한 건보다 많/);
});

test("파일·행·검증 표식·경로·상태가 바뀌면 제출을 거부한다", () => {
  const state={status:"validated",sha256:"hash",marker:"marker",rows:validationRows(valid())};
  const current={sha256:"hash",marker:"marker",rows:state.rows,pathname:VALIDATION_PATH};
  assertPending(state,current);
  for (const change of [{sha256:"other"}, {marker:""}, {rows:[]}, {pathname:RESULT_PATH}]) {
    assert.throws(() => assertPending(state,{...current,...change}));
  }
  assert.throws(() => assertPending({...state,status:"submitting"},current));
});

test("제출 시작·결과 불명·접수 완료 파일은 자동 재제출하지 않는다", () => {
  for (const status of ["submitting","submission_unknown","submitted"]) {
    assert.throws(() => assertNotSubmitted({hash:{status}},"hash"));
  }
  assertNotSubmitted({},"hash");
});

test("결과 페이지 경로·완료 문구·실제 번호가 모두 있어야 성공 후보로 분류한다", () => {
  for (const text of ["제출결과조회", "제출 완료 접수번호", "접수번호 123456789012", "신고 실패 접수번호 123456789012"]) {
    assert.equal(classifyResult(RESULT_PATH,text),"submission_unknown");
  }
  assert.equal(classifyResult(VALIDATION_PATH,"제출 완료 접수번호 123456789012"),"submission_unknown");
  assert.equal(classifyResult(RESULT_PATH,"제출 완료 접수번호 123456789012"),"submitted");
});

test("접수번호 없는 실제 완료 화면은 제출한 행이 보여야 완료로 본다", () => {
  const rows=[{jurisdiction:"가상시",name:"가상인",year:"2026",due_date:"2027-03-02",payable:2323220}];
  const done="양도소득분 회계파일신고가 정상적으로 완료되었습니다.\n1\t가상시\t가상인\t2026\t2027-03-02\t2,323,220\n신고내역";
  assert.equal(classifyResult(RESULT_PATH,done,rows),"submitted");
  assert.equal(classifyResult(RESULT_PATH,done.replace("가상인","다른인"),rows),"submission_unknown");
  assert.equal(classifyResult(RESULT_PATH,done.replace("2,323,220","1,000"),rows),"submission_unknown");
  assert.equal(classifyResult(RESULT_PATH,done,[]),"submission_unknown");
});

async function fixture(t, options={}) {
  const dir=await mkdtemp(join(tmpdir(),"wetax-test-"));
  t.after(async()=>{await rm(dir,{recursive:true,force:true}); delete globalThis.taskSpace; delete globalThis.takeOverTaskSpace;});
  const filing=join(dir,"가상.Y13");
  const raw=Buffer.from("synthetic-file");
  await writeFile(filing,raw);
  const config={action:"prepare",filing,sha256:createHash("sha256").update(raw).digest("hex"),
    state_file:join(dir,"state.json"),cancel_file:join(dir,"cancel"),space_name:"unit-test",
    owner:"가상인",payable:1000,year:"2026",settle_ms:3,settle_poll_ms:1,  // 신고 파일에서 읽은 값과 화면이 그대로인지 볼 시간
    // 아래 예전 시험은 프로그램이 제출 단추를 누르는 명시적 선택(auto_submit)을 본다. 기본(사용자 제출)은 user 시험이 본다.
    auto_submit:options.auto_submit ?? true, user_submit_wait_ms:options.wait_ms ?? 50, user_submit_poll_ms:1};
  const calls=[];
  const screen=valid();
  let listed=false;  // 「다음」을 눌러 검증 화면이 열렸다
  const page={label:"p1",
    async url(){return "https://www.wetax.go.kr/etr/lit/b0703/B070301M11.do";},
    async goto(url){
      calls.push(["goto",url]);
      // 업로드 화면으로 옮기면 제출 단추가 없는 화면이 된다. moveFails면 검증 뒤에는 그대로 남는다(옮기기 실패).
      if (url.endsWith("B070301M10.do") && !(options.moveFails && listed)) {
        screen.pathname="/etr/lit/b0703/B070301M10.do"; screen.submitVisible=false;
      }
    }, async waitForSelector(){}, async waitForFunction(){},
    async waitForURL(){}, async waitForLoadState(){},
    async setInputFiles(selector,files){calls.push(["upload",files]);},
    async click(selector){
      calls.push(["click",selector]);
      if (selector==='text="다음"') {listed=true; screen.pathname=VALIDATION_PATH; screen.submitVisible=true;}
      return {};
    },
    async armSubmit(){return options.armed ?? true;},
    async pressSubmit(){
      calls.push(["click","#btnSend"]);
      if (options.onSubmitClick) await options.onSubmitClick(config);
      return {pressed:true,dialog:{message: options.dialog ?? "제출하시겠습니까?"},...options.press};
    },
    async info(){return {};}, async acceptDialog(){calls.push(["accept"]);},
    async approveSubmit(c,what){calls.push(["approve",what]);return options.approve ?? true;},
    endSubmit(){calls.push(["endSubmit"]);},
    async evaluate(fn,arg){
      const source=fn.toString();
      if (source.replace(/\s/g,"")==="()=>location.pathname") {
        if (options.onPoll) await options.onPoll(config,screen);
        return options.paths?.length ? options.paths.shift() : VALIDATION_PATH;
      }
      if (source.includes('e.textContent.trim() === "로그아웃"')) return options.loggedIn ?? true;
      if (source.includes('querySelectorAll("h1,h2')) return null;
      if (source.includes("!!document.querySelector('input[type=\"file\"]')")) return options.uploadReady ? options.uploadReady.shift() : true;
      if (source.includes('dataset.yangdoseoksaValidation = value')) {screen.marker=arg;return;}
      if (source.includes('body:document.body.innerText')) return {pathname:RESULT_PATH,body:options.result ?? "제출결과조회"};
      return {...screen,...options.view};
    },
  };
  const task={spaceId:42,page(){return page;},async handOff(){calls.push(["handoff"]);}};
  globalThis.taskSpace=async()=>task;
  globalThis.takeOverTaskSpace=async()=>{calls.push(["takeover"]);return task;};
  return {dir,config,calls,screen,task};
}

test("prepare는 업로드·검증만 하고 제출 버튼을 누르지 않는다", async t => {
  const {config,calls}=await fixture(t);
  await run(config);
  assert(calls.some(c=>c[0]==="upload"));
  assert(!calls.some(c=>c[0]==="click" && c[1]==="#btnSend"));
  const state=JSON.parse(await readFile(config.state_file,"utf8"));
  assert.equal(state.status,"validated");
  assert.equal(state.sha256,config.sha256);
  assert(state.marker);
  await assert.rejects(access(config.state_file+".lock"));
});

test("로그인 필요 시 조작권을 넘기고 파일을 올리지 않는다",async t=>{
  const {config,calls}=await fixture(t,{loggedIn:false});
  await run(config);
  assert(calls.some(c=>c[0]==="handoff"));
  assert(!calls.some(c=>c[0]==="upload"));
  assert.equal(JSON.parse(await readFile(config.state_file,"utf8")).handed_off,true);
});

test("검증 오류에서는 제출하지 않는다",async t=>{
  const {config,calls}=await fixture(t,{view:{title:"신고서식 검증결과 오류가 발생했습니다."}});
  await run({...config,action:"run"});
  assert(!calls.some(c=>c[0]==="click" && c[1]==="#btnSend"));
});

test("제출 확인창이 다르면 승인하지 않고 재시작 때 재제출도 막는다",async t=>{
  const {config,calls}=await fixture(t,{dialog:"다른 알림"});
  await run({...config,action:"run"});
  const state=JSON.parse(await readFile(config.state_file,"utf8"));
  assert.equal(state.history[config.sha256].status,"submitting");
  assert(!calls.some(c=>c[0]==="accept"));
  const previous=calls.length;
  await run({...config,action:"run"});
  assert.equal(calls.length,previous);
});

test("누르기 바로 앞에 화면을 다시 확인하지 못하면 누르지 않고 이력도 남기지 않는다",async t=>{
  const {config,calls}=await fixture(t,{armed:false});
  const lines=[];
  await run({...config,action:"run"},m=>lines.push(m));
  assert(!calls.some(c=>c[0]==="click" && c[1]==="#btnSend"));
  assert(lines.some(m=>m.startsWith("ERROR ") && m.includes("누르지 않았습니다")));
  assert.equal(JSON.parse(await readFile(config.state_file,"utf8")).history?.[config.sha256],undefined);
});

test("눌렀는지 알 수 없으면 확인 창이 떠 있어도 승인하지 않고, 다시 실행해도 누르지 않는다",async t=>{
  const {config,calls}=await fixture(t,{press:{pressed:false}});
  await run({...config,action:"run"});
  assert(!calls.some(c=>c[0]==="accept"));
  assert.equal(JSON.parse(await readFile(config.state_file,"utf8")).history[config.sha256].status,"submitting");
  await run({...config,action:"run"});
  assert.equal(calls.filter(c=>c[0]==="click" && c[1]==="#btnSend").length,1);
});

test("제출 확인창에서 파일이 바뀌면 승인하지 않는다",async t=>{
  const {config,calls}=await fixture(t,{onSubmitClick:async c=>writeFile(c.filing,"changed")});
  await run({...config,action:"run"});
  assert(!calls.some(c=>c[0]==="accept"));
});

test("결과 미확인은 성공으로 바꾸지 않고 중복 실행을 막는다",async t=>{
  const {config,calls}=await fixture(t);
  await run({...config,action:"run"});
  assert(calls.some(c=>c[0]==="accept"));
  const state=JSON.parse(await readFile(config.state_file,"utf8"));
  assert.equal(state.status,"submission_unknown");
  assert.equal(state.history[config.sha256].status,"submission_unknown");
});

test("취소 요청 후에는 브라우저에 쓰지 않는다",async t=>{
  const {config,calls}=await fixture(t);
  await writeFile(config.cancel_file,"");
  await run(config);
  assert.equal(calls.length,0);
});

test("검증 완료 화면에서 새로고침하면 이전 검증으로 제출하지 않는다",async t=>{
  const {config,calls,screen}=await fixture(t);
  await run(config);
  screen.marker="";
  await run({...config,action:"submit"});
  assert(!calls.some(c=>c[0]==="click" && c[1]==="#btnSend"));
});

test("완료 문구·번호가 있으면 결과를 기록하고 동일 파일 재제출을 차단한다",async t=>{
  const {config,calls}=await fixture(t,{result:"제출 완료 접수번호 123456789012"});
  await run({...config,action:"run"});
  assert(calls.some(c=>c[0]==="accept"));
  assert(calls.some(c=>c[0]==="handoff"));
  const state=JSON.parse(await readFile(config.state_file,"utf8"));
  assert.equal(state.status,"submitted");
  const count=calls.length;
  await run({...config,action:"run"});
  assert.equal(calls.length,count);
});

test("다른 실행의 잠금이 있으면 브라우저에 접근하지 않는다",async t=>{
  const {config,calls}=await fixture(t);
  await writeFile(config.state_file+".lock", "other-owner");
  await run(config);
  assert.equal(calls.length,0);
  assert.equal(await readFile(config.state_file+".lock","utf8"),"other-owner");
});

test("제출 확인창이 열린 뒤 취소되면 승인하지 않는다",async t=>{
  const {config,calls}=await fixture(t,{onSubmitClick:async c=>writeFile(c.cancel_file,"")});
  await run({...config,action:"run"});
  assert(!calls.some(c=>c[0]==="accept"));
  assert.equal(JSON.parse(await readFile(config.state_file,"utf8")).history[config.sha256].status,"submitting");
});

test("로그인 인계 뒤 사용자 명시적 이어가기에서만 조작권을 이어받는다",async t=>{
  const options={loggedIn:false};
  const {config,calls}=await fixture(t,options);
  await run(config);
  options.loggedIn=true;
  await run({...config,resume_login:true});
  assert.equal(calls.filter(c=>c[0]==="takeover").length,1);
  assert.equal(JSON.parse(await readFile(config.state_file,"utf8")).status,"validated");
});

test("회계파일신고 화면이 로그인 화면이면 자동 로그인을 한 번 하고 다시 연다",async t=>{
  const {config,calls,task}=await fixture(t,{uploadReady:[false,true]});
  const driver={async connect(){return task;},async login(){calls.push(["login"]);}};
  await run(config,()=>{},driver);
  assert.equal(calls.filter(c=>c[0]==="login").length,1);
  assert(calls.some(c=>c[0]==="upload"));
});

test("Ego Lite 검증 중 로그인이 끊기면 처음 로그인 필요와 같이 넘기고 파일을 올리지 않는다",async t=>{
  const {config,calls}=await fixture(t,{uploadReady:[false]});
  const lines=[];
  await run(config,line=>lines.push(line));
  assert(calls.some(c=>c[0]==="handoff"));
  assert(!calls.some(c=>c[0]==="upload"));
  assert(lines.some(l=>l.includes('"status":"login_required"')));
  assert.equal(JSON.parse(await readFile(config.state_file,"utf8")).status,"login_required");
});

test("다시 로그인해도 끊겨 있으면 파일을 올리지 않고 멈춘다",async t=>{
  const {config,calls,task}=await fixture(t,{uploadReady:[false,false]});
  const driver={async connect(){return task;},async login(){calls.push(["login"]);}};
  const lines=[];
  await run(config,line=>lines.push(line),driver);
  assert.equal(calls.filter(c=>c[0]==="login").length,1);
  assert(!calls.some(c=>c[0]==="upload"));
  assert(lines.some(l=>l.startsWith("ERROR") && l.includes("끊겨")));
});

test("기본(사용자 제출)은 제출 단추·확인 창을 누르지 않고 사용자가 낸 결과 화면을 읽는다",async t=>{
  const {config,calls}=await fixture(t,{auto_submit:false,paths:[VALIDATION_PATH,VALIDATION_PATH,RESULT_PATH],
    result:"제출 완료 접수번호 123456789012",wait_ms:5000});
  const lines=[];
  await run({...config,action:"run"},m=>lines.push(m));
  assert(!calls.some(c=>c[0]==="click" && c[1]==="#btnSend"));
  assert(!calls.some(c=>c[0]==="accept"));
  assert(lines.includes("STEP 제출 대기(사용자가 직접 제출)"));
  assert.equal(JSON.parse(await readFile(config.state_file,"utf8")).history[config.sha256].status,"submitted");
});

test("사용자가 누르지 않은 채 시간이 지나면 이력을 되돌려 다시 진행할 수 있다",async t=>{
  const {config,calls}=await fixture(t,{auto_submit:false});
  const lines=[];
  await run({...config,action:"run"},m=>lines.push(m));
  assert(lines.some(m=>m.startsWith("ERROR ") && m.includes("제출하지 않았습니다")));
  const state=JSON.parse(await readFile(config.state_file,"utf8"));
  assert.equal(state.history[config.sha256],undefined);
  assert.equal(state.status,"validated");
  assert(!calls.some(c=>c[0]==="click" && c[1]==="#btnSend"));
});

test("기다리는 중 화면이 검증 화면에서 벗어났으면(눌렀을 수 있음) 시간이 지나도 이력을 남겨 재제출을 막는다",async t=>{
  const {config,calls}=await fixture(t,{auto_submit:false,onPoll:async(c,screen)=>{screen.pathname="/etr/other.do";}});
  const lines=[];
  await run({...config,action:"run"},m=>lines.push(m));
  assert(lines.some(m=>m.startsWith("ERROR ") && m.includes("자동 재제출하지 않습니다")));
  assert.equal(JSON.parse(await readFile(config.state_file,"utf8")).history[config.sha256].status,"submitting");
  const count=calls.length;
  await run({...config,action:"run"});
  assert.equal(calls.length,count);
});

test("기다리는 중 취소하면 누르기 전이면 이력을 되돌린다",async t=>{
  const {config,calls}=await fixture(t,{auto_submit:false,wait_ms:5000,onPoll:async c=>writeFile(c.cancel_file,"")});
  const lines=[];
  await run({...config,action:"run"},m=>lines.push(m));
  assert(lines.some(m=>m.includes("제출 단추를 누르기 전이라 제출하지 않았습니다")));
  assert.equal(JSON.parse(await readFile(config.state_file,"utf8")).history[config.sha256],undefined);
  assert(!calls.some(c=>c[0]==="click" && c[1]==="#btnSend"));
});

test("되돌리기 전에 화면을 제출 단추가 없는 곳으로 옮기지 못하면 이력을 지우지 않는다",async t=>{
  const {config}=await fixture(t,{auto_submit:false,moveFails:true});
  const lines=[];
  await run({...config,action:"run"},m=>lines.push(m));
  assert(lines.some(m=>m.startsWith("ERROR ") && m.includes("제출 여부를 모릅니다")));
  assert.equal(JSON.parse(await readFile(config.state_file,"utf8")).history[config.sha256].status,"submitting");
});

test("확인 창이 떠 있으면(사용자가 누르는 중) 시간이 지나도 이력을 되돌리지 않는다",async t=>{
  const {config,calls}=await fixture(t,{auto_submit:false});
  const lines=[];
  const page=(await globalThis.taskSpace()).page();
  page.info=async()=>({dialog:{type:"confirm",message:"제출하시겠습니까?"}});
  await run({...config,action:"run"},m=>lines.push(m));
  assert.equal(JSON.parse(await readFile(config.state_file,"utf8")).history[config.sha256].status,"submitting");
  assert.equal(calls.filter(c=>c[0]==="goto" && c[1].endsWith("B070301M10.do")).length,1);  // 처음 업로드 화면만. 되돌리려 옮기지 않았다
  assert(lines.some(m=>m.includes("제출 여부를 모릅니다")));
});

test("확인 창이 떠 있을 때 목록이 달라지면 알리기만 하고 화면을 옮기지 않는다",async t=>{
  const {config,calls}=await fixture(t,{auto_submit:false,onPoll:async(c,screen)=>{screen.rows=[];}});
  const page=(await globalThis.taskSpace()).page();
  page.info=async()=>({dialog:{type:"confirm",message:"제출하시겠습니까?"}});
  const lines=[];
  await run({...config,action:"run"},m=>lines.push(m));
  assert.equal(lines.filter(m=>m.startsWith("대조 제출 목록")).length,1);
  assert.equal(calls.filter(c=>c[0]==="goto" && c[1].endsWith("B070301M10.do")).length,1);
  assert(lines.some(m=>m.startsWith("ERROR ") && m.includes("제출 여부를 모릅니다")));
  assert.equal(JSON.parse(await readFile(config.state_file,"utf8")).history[config.sha256].status,"submitting");
});

test("제출 단계에서 멈춘 파일은 다시 실행하면 「확인 필요」로 알리고 브라우저에 쓰지 않는다",async t=>{
  const {config,calls}=await fixture(t,{auto_submit:false,moveFails:true});
  await run({...config,action:"run"});
  const before=calls.length;
  const lines=[];
  await run({...config,action:"run"},m=>lines.push(m));
  assert.equal(calls.length,before);
  assert(lines.some(m=>m.includes("확인 필요 풀기")));
});

test("auto_submit도 사용자가 확인 창에서 「예」를 누르지 않으면 제출 단추를 누르지 않고 이력도 남기지 않는다",async t=>{
  const {config,calls}=await fixture(t,{approve:false});
  const lines=[];
  await run({...config,action:"run"},line=>lines.push(line));
  assert(calls.some(c=>c[0]==="approve"));
  assert(!calls.some(c=>c[0]==="click" && c[1]==="#btnSend"));
  assert(!calls.some(c=>c[0]==="accept"));
  assert(lines.some(l=>l.startsWith("ERROR ") && l.includes("「예」를 받지 못해")));
  const state=JSON.parse(await readFile(config.state_file,"utf8"));
  assert.equal(state.history?.[config.sha256],undefined);  // 「제출 여부 확인 필요」로도 남기지 않는다
});

test("승인 수단이 없는 브라우저(Ego Lite)는 auto_submit으로도 누르지 않는다",async t=>{
  const {config,calls,task}=await fixture(t);
  const page=task.page();
  delete page.approveSubmit;
  const lines=[];
  await run({...config,action:"run"},line=>lines.push(line));
  assert(!calls.some(c=>c[0]==="click" && c[1]==="#btnSend"));
  assert(lines.some(l=>l.startsWith("ERROR ")));
});

// ---- 제출 단추를 누르기 직전 대조: 신고 파일의 신고인과 위택스 신고 목록의 성명(2026-12-23 사용자 승인) ----

test("신고인 대조: 같음·다름·확인 못 함을 가르고, 못 읽은 것을 같음으로 보이지 않는다", () => {
  assert(compareOwner("가상인", " 가 상 인 ").line.endsWith("같음"));
  assert.equal(compareOwner("가상인", "가상인").stop, "");
  const other=compareOwner("가상인","가상타인");
  assert(other.line.includes("다름") && !other.line.includes("같음"));
  assert(other.stop.includes("가상인") && other.stop.includes("가상타인"));
  for (const [owner,screen] of [["","가상인"],[undefined,"가상인"],["가상인",""],["가상인","-"],["가상인","가*인"]]) {
    const unknown=compareOwner(owner,screen);
    assert(unknown.line.includes("확인 못 함") && !unknown.line.includes("같음"), `${owner}/${screen}`);
    assert(unknown.stop.includes("확인하지 못했습니다"));  // 확인하지 못해도 멈춘다(2026-12-24)
  }
  assert(compareOwner("가상인","나*인").stop);  // 가려져 있어도 보이는 글자가 다르면 다름
  assert(!COMPARE_STEP.includes("STEP 제출"));  // 신고 창이 그 문구로 제출 뒤 취소를 경고한다
});

test("사용자 제출 대기 바로 앞에 신고인 대조를 보인다",async t=>{
  const {config}=await fixture(t,{auto_submit:false});
  const lines=[];
  await run({...config,action:"run",owner:"가상인"},m=>lines.push(m));
  const step=lines.indexOf("STEP 제출 대기(사용자가 직접 제출)");
  assert(step>=4);
  assert.equal(lines[step-4],COMPARE_STEP);
  ["대조 성명","대조 납부예정금액","대조 귀속연도"].forEach((head,i)=>
    assert(lines[step-3+i].startsWith(head) && lines[step-3+i].endsWith("같음")));
});

test("신고 파일의 신고인과 위택스 신고 목록의 성명이 다르면 제출 대기로 가지 않고 멈춘다",async t=>{
  const {config,calls}=await fixture(t,{auto_submit:false});
  const lines=[];
  await run({...config,action:"run",owner:"가상타인"},m=>lines.push(m));
  assert(!lines.some(m=>m.startsWith("STEP 제출")));
  assert(lines.some(m=>m.startsWith("대조 성명") && m.includes("다름")));
  assert(lines.some(m=>m.startsWith("ERROR ") && m.includes("가상타인") && m.includes("가상인")));
  assert(!lines.some(m=>m.startsWith("RESULT ")));
  const state=JSON.parse(await readFile(config.state_file,"utf8"));
  assert.equal(state.history?.[config.sha256],undefined);  // 제출 단계 이력을 남기지 않는다
  assert(!calls.some(c=>c[0]==="click" && c[1]==="#btnSend"));
  assert.equal(calls.at(-1)[0],"goto");  // 다른 사람의 목록과 제출 단추를 화면에 남겨 두지 않는다
  assert(calls.at(-1)[1].endsWith("B070301M10.do"));
  await assert.rejects(access(config.state_file+".lock"));
});

test("신고 파일에서 성명·금액·귀속연도를 읽지 못하면 파일을 올리기 전에 멈춘다",async t=>{
  for (const missing of [{owner:""},{payable:null},{year:""}]) {
    const {config,calls}=await fixture(t);
    const lines=[];
    await run({...config,...missing},m=>lines.push(m));
    assert(lines.some(m=>m.startsWith("ERROR ") && m.includes("읽지 못해")));
    assert.deepEqual(calls,[]);
  }
});

test("신고 파일과 신고 목록: 성명·납부예정금액·귀속연도가 모두 같아야 멈추지 않는다", () => {
  const file={owner:"가상인",payable:0,year:"2026"};
  const row={name:"가상인",payable:0,year:"2026"};
  assert.equal(compareFiling(file,row).stop,"");
  assert(compareFiling(file,row).lines.every(line=>line.endsWith("같음")));
  for (const [change,word] of [[{payable:10},"납부예정금액이 다릅니다"],[{year:"2025"},"귀속연도가 다릅니다"],
    [{name:"가상타인"},"성명"],[{payable:NaN},"확인하지 못했습니다"]]) {
    assert(compareFiling(file,{...row,...change}).stop.includes(word));
  }
  assert(compareFiling({...file,payable:null},row).stop);  // 못 읽은 금액을 0원과 같다고 보지 않는다
});

test("신고인 표기: 전각·반각과 영문 대소문자는 같게 보고 ○·＊도 가림표로 본다(홈택스와 같은 규칙)", () => {
  for (const [file,screen,verdict] of [["KIM GASANG","kim gasang","같음"],["Kim","ＫＩＭ","같음"],["가상갑","가상갑　","같음"],
    ["가상갑","가○갑","확인 못 함"],["가상갑","가＊갑","확인 못 함"],["가상갑","가*갑","확인 못 함"],
    ["가상갑","나○갑","다름"],["가상갑","나＊갑","다름"],["가상갑","가상갑 외 1명","다름"],["가상갑","가상을","다름"]]) {
    assert.equal(compareOwner(file,screen).verdict,verdict,`${file}/${screen}`);
  }
});

test("위택스가 성명 차이로 멈추면 홈택스 접수와 별개임을 알린다", async t => {
  const {config}=await fixture(t,{auto_submit:false});
  const lines=[];
  await run({...config,action:"run",owner:"가상타인"},m=>lines.push(m));
  const error=lines.find(m=>m.startsWith("ERROR "));
  assert(error.includes("홈택스 신고가 이미 접수됐으면 다시 하지 말고 위택스만 다시 진행하세요"));
  assert.match(error,/다시 진행하기 전에 위택스 신고내역/);
});

test("결과 화면의 성명·금액은 다른 글자의 일부여서는 안 된다", () => {
  const rows=[{jurisdiction:"가상시",name:"가상인",year:"2026",due_date:"2027-03-02",payable:1000}];
  const done=(name,amount)=>`양도소득분 회계파일신고가 정상적으로 완료되었습니다.\n1\t가상시\t${name}\t2026\t2027-03-02\t${amount}\n신고내역`;
  assert.equal(classifyResult(RESULT_PATH,done("가상인","1,000"),rows),"submitted");
  assert.equal(classifyResult(RESULT_PATH,done("가상인","1,000원"),rows),"submitted");
  for (const [name,amount] of [["가상인수","1,000"],["가상인","21,000"],["가상인","1,000,000"]]) {
    assert.equal(classifyResult(RESULT_PATH,done(name,amount),rows),"submission_unknown",`${name} ${amount}`);
  }
});

test("결과 화면으로 넘어가는 순간에 읽다 끊겨도 이어서 접수를 확인한다", async t => {
  let broken=0;
  const {config}=await fixture(t,{auto_submit:false,wait_ms:3000,
    async onPoll(){ if (!broken++) throw new Error("page.evaluate: Execution context was destroyed, most likely because of a navigation"); },
    paths:[RESULT_PATH], result:"제출 완료 접수번호 123456789012"});
  const lines=[];
  await run({...config,action:"run"},m=>lines.push(m));
  assert.equal(JSON.parse(lines.find(m=>m.startsWith("RESULT ")).slice(7)).status,"submitted");
});

test("다른 브라우저 실행이 남긴 「확인 필요」도 파일을 올리기 전에 막는다", async t => {
  const {config,calls,dir}=await fixture(t,{auto_submit:false});
  const other=join(dir,"other.json");
  await writeFile(other,JSON.stringify({history:{[config.sha256]:{status:"submitting"}}}));
  const lines=[];
  await run({...config,action:"run",other_state_file:other},m=>lines.push(m));
  assert(lines.some(m=>m.startsWith("ERROR ") && m.includes("제출 여부를 모릅니다")));
  assert(!calls.some(c=>c[0]==="upload"));
});

test("누름을 지켜보지 못하는 화면(Ego Lite)도 결과 화면에 가 있으면 「확인 필요」로 남긴다", async t => {
  for (const pathname of [RESULT_PATH,"/etr/lit/b0703/other.do"]) {
    const {config,calls}=await fixture(t,{auto_submit:false,view:{pathname,rows:[]}});
    const lines=[];
    await run({...config,browser:"ego"},m=>lines.push(m));
    assert(lines.some(m=>m.startsWith("ERROR ") && m.includes("제출 여부를 모릅니다")),lines.at(-1));
    assert.equal(JSON.parse(await readFile(config.state_file,"utf8")).history[config.sha256].status,"submitting");
    if (pathname===RESULT_PATH) assert.notEqual(calls.at(-1)[0],"goto");  // 접수 결과가 보이는 화면을 떠나지 않는다
  }
});

test("브라우저 오류 글은 그대로 내지 않고 우리말 까닭으로 감싼다", async t => {
  const {config,task}=await fixture(t,{auto_submit:false});
  task.page().waitForURL=async()=>{throw new Error('page.waitForURL: Timeout 30000ms exceeded.\nwaiting for text="다음"');};
  const lines=[];
  await run(config,m=>lines.push(m));
  assert.match(lines.at(-1),/^ERROR 위택스 화면을 읽거나 조작하지 못했습니다\(page.waitForURL: Timeout 30000ms exceeded\.\)\. /);
});

test("도는 동안 잠금 파일에 어느 신고인지 남긴다", async t => {
  let lock;
  const {config}=await fixture(t,{onSubmitClick:async c=>{lock=JSON.parse(await readFile(c.state_file+".lock","utf8"));}});
  await run({...config,action:"run"},()=>{});
  assert.deepEqual(lock,{sha256:config.sha256,filing:"가상.Y13"});
});
