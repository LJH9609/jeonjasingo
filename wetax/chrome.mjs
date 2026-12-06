// 실제 실행용 Chrome 연결. 검증/제출 로직은 Ego Lite와 runtime.mjs를 함께 사용한다.
import { chromium } from "playwright-core";
import { spawn, execFile } from "node:child_process";
import { promisify } from "node:util";
import { mkdir, access } from "node:fs/promises";
import { join } from "node:path";

const PORT = 9334;
const ENDPOINT = `http://127.0.0.1:${PORT}`;
const execute = promisify(execFile);

export class ChromePage {
  constructor(page) {
    this.raw = page;
    this.label = "p1";
    this.dialog = null;
    page.on("dialog", dialog => { this.dialog = dialog; });
  }
  url() { return this.raw.url(); }
  goto(...args) { return this.raw.goto(...args); }
  evaluate(...args) { return this.raw.evaluate(...args); }
  waitForSelector(...args) { return this.raw.waitForSelector(...args); }
  waitForFunction(...args) { return this.raw.waitForFunction(...args); }
  waitForURL(...args) { return this.raw.waitForURL(...args); }
  waitForLoadState(...args) { return this.raw.waitForLoadState(...args); }
  setInputFiles(selector, files) { return this.raw.locator(selector).setInputFiles(files); }
  async click(selector) {
    let heard;
    const dialogEvent = new Promise(resolve => { heard = dialog => resolve(dialog); });
    this.raw.once("dialog", heard);
    const clicking = this.raw.locator(selector).click();
    try {
      await Promise.race([clicking, dialogEvent]);
      this.pendingClick = clicking;
      clicking.catch(() => {});
      return this.dialog ? {dialog:{type:this.dialog.type(), message:this.dialog.message()}} : {};
    } finally { this.raw.off("dialog", heard); }
  }
  async info() { return {dialog:this.dialog ? {type:this.dialog.type(),message:this.dialog.message()} : null}; }
  async acceptDialog() {
    if (!this.dialog) return false;
    const dialog = this.dialog;
    this.dialog = null;
    await dialog.accept();
    if (this.pendingClick) await this.pendingClick;
    return true;
  }
}

async function alive() {
  try { return (await fetch(ENDPOINT + "/json/version", {signal:AbortSignal.timeout(1000)})).ok; }
  catch { return false; }
}

export const chromeDriver = {
  async connect(config) {
    if (config.headless) throw new Error("화면 모드 전체 검증이 끝나지 않아 헤드리스 실행을 허용하지 않습니다.");
    if (!await alive()) {
      const executable = join(process.env.PROGRAMFILES || "C:/Program Files", "Google/Chrome/Application/chrome.exe");
      await access(executable);
      const profile = join(process.env.LOCALAPPDATA, "yangdoseoksa", "wetax-chrome");
      await mkdir(profile,{recursive:true});
      const child = spawn(executable,[`--remote-debugging-port=${PORT}`,`--user-data-dir=${profile}`,
        "--no-first-run","--no-default-browser-check","https://www.wetax.go.kr/login.do"],
        {stdio:"ignore",detached:true,windowsHide:true});
      child.unref();
      const deadline=Date.now()+20000;
      while (!await alive()) {
        if (Date.now()>deadline) throw new Error("위택스 전용 Chrome을 열지 못했습니다.");
        await new Promise(resolve=>setTimeout(resolve,250));
      }
    }
    const browser=await chromium.connectOverCDP(ENDPOINT);
    const context=browser.contexts()[0];
    const candidates=context.pages().filter(p=>p.url().startsWith("https://www.wetax.go.kr/"));
    const raw=candidates.at(-1) ?? await context.newPage();
    const page=new ChromePage(raw);
    // Chrome은 사용자 실행이므로 Ego 작업공간/조작권과 별도이며 창과 인증 상태는 유지한다.
    return {spaceId:`chrome:${PORT}`,page:()=>page,handOff:async()=>{}};
  },
  async login(config) {
    try {
      const result=await execute(config.python_executable,["-m","wetax.login","login"],
        {cwd:config.repo_root,windowsHide:true,encoding:"utf8",timeout:120000});
      if (!result.stdout.includes('"logged_in":true')) throw new Error("not-logged-in");
    } catch (err) {
      const out = String(err?.stdout || "");
      if (err?.code === 4 || out.includes("AUTH_BLOCKED")) {
        throw new Error("공동인증서 비밀번호가 직전 로그인에서 거절되어 잠금 방지 중입니다. 「자동 로그인 설정」에서 비밀번호를 확인한 뒤 다시 저장하세요.");
      }
      if (err?.code === 3 || out.includes("NEED_LOGIN")) {
        throw new Error("위택스 자동 로그인 설정이 없습니다. 「자동 로그인 설정」에서 공동인증서 정보를 먼저 등록하세요.");
      }
      throw new Error("위택스 자동 로그인을 완료하지 못했습니다. 「자동 로그인 설정」과 Chrome의 인증 안내를 확인하세요.");
    }
  },
};
