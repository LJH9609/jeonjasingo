import test from "node:test";
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { ChromePage, chromeDriver } from "../wetax/chrome.mjs";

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
