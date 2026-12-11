import test from "node:test";
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { createServer } from "node:net";
import { createHash } from "node:crypto";
import { ChromePage, chromeDriver, connectWithRecovery, responds, STUCK_MESSAGE } from "../wetax/chrome.mjs";

test("Chrome 어댑터는 공유 엔진의 파일 입력을 그대로 연결한다",async()=>{
  const raw=new EventEmitter();
  const seen=[];
  raw.locator=selector=>({setInputFiles:async files=>seen.push([selector,files])});
  raw.url=()=>"https://www.wetax.go.kr/";
  const page=new ChromePage(raw);
  await page.setInputFiles("input[type=file]",["C:/가상.Y13"]);
  assert.deepEqual(seen,[["input[type=file]",["C:/가상.Y13"]]]);
  assert.equal(page.url(),"https://www.wetax.go.kr/");
});

test("Chrome 제출 확인창을 자동 승인하지 않고 공유 엔진의 확인을 기다린다",async()=>{
  const raw=new EventEmitter();
  let complete;
  let accepted=false;
  raw.locator=()=>({click:()=>new Promise(resolve=>{
    complete=resolve;
    queueMicrotask(()=>raw.emit("dialog",{
      type:()=>"confirm",message:()=>"제출하시겠습니까?",
      accept:async()=>{accepted=true;complete();},
    }));
  })});
  const page=new ChromePage(raw);
  const receipt=await page.click("#btnSend");
  assert.equal(accepted,false);
  assert.equal(receipt.dialog.message,"제출하시겠습니까?");
  assert.equal((await page.info()).dialog.type,"confirm");
  await page.acceptDialog();
  assert.equal(accepted,true);
  assert.equal((await page.info()).dialog,null);
});

test("Chrome 일반 버튼은 새 확인창이 없어도 끝나고 임시 리스너를 남기지 않는다",async()=>{
  const raw=new EventEmitter();
  raw.locator=()=>({click:async()=>{}});
  const page=new ChromePage(raw);
  assert.deepEqual(await page.click('text="다음"'),{});
  assert.equal(raw.listenerCount("dialog"),1);
});

test("미검증 헤드리스 실행은 Chrome 연결 전에 차단한다",async()=>{
  await assert.rejects(()=>chromeDriver.connect({headless:true}),/헤드리스 실행을 허용하지 않습니다/);
});

function timeoutError() { const err=new Error("Timeout exceeded"); err.name="TimeoutError"; return err; }

function fakeTabs(responsive, targets=[{id:"old",title:"",url:"https://www.wetax.go.kr/login.do",webSocketDebuggerUrl:"ws://x/old"}]) {
  const seen={opened:[],closed:[]};
  return {seen,tools:{
    targets:async()=>targets,
    open:async url=>{seen.opened.push(url);return {id:"new",webSocketDebuggerUrl:"ws://x/new"};},
    close:async id=>{seen.closed.push(id);},
    responds:async url=>responsive.has(url),
  }};
}

test("정상 연결이면 탭을 건드리지 않는다",async()=>{
  const {seen,tools}=fakeTabs(new Set());
  const waits=[];
  assert.equal(await connectWithRecovery(async ms=>{waits.push(ms);return "browser";},tools),"browser");
  assert.deepEqual(waits,[25000]);
  assert.deepEqual(seen,{opened:[],closed:[]});
});

test("응답 없는 탭은 위택스 새 탭으로 바꾸고 다시 붙는다",async()=>{
  const {seen,tools}=fakeTabs(new Set(["ws://x/new"]));
  const waits=[];
  const browser=await connectWithRecovery(async ms=>{waits.push(ms);if(waits.length===1)throw timeoutError();return "browser";},tools,50);
  assert.equal(browser,"browser");
  assert.deepEqual(waits,[25000,60000]);
  assert.deepEqual(seen,{opened:["https://www.wetax.go.kr/login.do"],closed:["old"]});
});

test("새 탭도 응답하지 않으면 안내·권한 창을 확인하라는 오류로 끝난다",async()=>{
  const {seen,tools}=fakeTabs(new Set());
  await assert.rejects(()=>connectWithRecovery(async()=>{throw timeoutError();},tools,50),
    err=>err.message===STUCK_MESSAGE&&/안내·권한 창/.test(err.message));
  assert.deepEqual(seen.closed,["new"]);
});

test("확인 창이 떠 있거나 늦게 답하는 화면 탭(제목 있음)은 닫지 않고 안내 오류로 끝난다",async()=>{
  const {seen,tools}=fakeTabs(new Set(["ws://x/new"]),[
    {id:"blank",title:"",url:"about:blank",webSocketDebuggerUrl:"ws://x/blank"},
    {id:"confirm",title:"위택스",url:"https://www.wetax.go.kr/etr/lit/b0702/B070202M12.do",webSocketDebuggerUrl:"ws://x/confirm"},
  ]);
  await assert.rejects(()=>connectWithRecovery(async()=>{throw timeoutError();},tools,50),
    err=>err.message===STUCK_MESSAGE&&/확인 창/.test(err.message)&&/PC가 바쁘면/.test(err.message));
  assert.deepEqual(seen,{opened:[],closed:[]});
});

test("멈춘 빈 탭은 계산에 답해도 바꾼다",async()=>{
  const {seen,tools}=fakeTabs(new Set(["ws://x/old","ws://x/new"]));
  const waits=[];
  await connectWithRecovery(async ms=>{waits.push(ms);if(waits.length===1)throw timeoutError();return "browser";},tools,50);
  assert.deepEqual(seen,{opened:["https://www.wetax.go.kr/login.do"],closed:["old"]});
});

test("탭이 모두 답하는데 연결이 안 되면 PC가 바쁠 수 있다고 알린다",async()=>{
  const {seen,tools}=fakeTabs(new Set(["ws://x/old"]),[{id:"old",title:"위택스",url:"https://www.wetax.go.kr/",webSocketDebuggerUrl:"ws://x/old"}]);
  await assert.rejects(()=>connectWithRecovery(async()=>{throw timeoutError();},tools,50),/PC가 바쁘면 잠시 뒤 다시 실행/);
  assert.deepEqual(seen,{opened:[],closed:[]});
});

test("시간 초과가 아닌 연결 오류는 그대로 올린다",async()=>{
  const {seen,tools}=fakeTabs(new Set());
  await assert.rejects(()=>connectWithRecovery(async()=>{throw new Error("ECONNREFUSED");},tools),/ECONNREFUSED/);
  assert.deepEqual(seen.opened,[]);
});

function fakeDevtoolsTab(answer) {
  // 웹소켓 손잡기만 하고, answer면 id 1에 답하는 가짜 devtools 탭.
  const sockets=[];
  const server=createServer(socket=>{
    sockets.push(socket);
    let handshaken=false;
    socket.on("data",data=>{
      if (!handshaken) {
        const key=/Sec-WebSocket-Key: (.+)\r\n/i.exec(data.toString())[1].trim();
        const accept=createHash("sha1").update(key+"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest("base64");
        socket.write(`HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: ${accept}\r\n\r\n`);
        handshaken=true;
        return;
      }
      if (!answer) return;
      const payload=Buffer.from(JSON.stringify({id:1,result:{}}));
      socket.write(Buffer.concat([Buffer.from([0x81,payload.length]),payload]));
    });
  });
  return new Promise(resolve=>server.listen(0,"127.0.0.1",()=>resolve({
    url:`ws://127.0.0.1:${server.address().port}/devtools/page/X`,
    close:()=>{sockets.forEach(s=>s.destroy());server.close();},
  })));
}

test("응답하는 탭과 답이 없는 탭을 가려낸다",async()=>{
  const good=await fakeDevtoolsTab(true);
  const silent=await fakeDevtoolsTab(false);
  try {
    assert.equal(await responds(good.url,3000),true);
    assert.equal(await responds(silent.url,300),false);
  } finally { good.close(); silent.close(); }
});
