// 실제 실행용 Chrome 연결. 검증/제출 로직은 Ego Lite와 runtime.mjs를 함께 사용한다.
import { chromium } from "playwright-core";
import { spawn, execFile } from "node:child_process";
import { promisify } from "node:util";
import { mkdir, access } from "node:fs/promises";
import { join } from "node:path";
import { connect as connectSocket } from "node:net";
import { randomBytes } from "node:crypto";

const PORT = 9334;
const ENDPOINT = `http://127.0.0.1:${PORT}`;
const execute = promisify(execFile);
const LOGIN_URL = "https://www.wetax.go.kr/login.do";
// 붙을 때 응답 없는 탭이 있으면 Playwright 연결이 그 탭을 기다리며 멈춘다.
// 처음 연결은 짧게 기다리고, 넘기면 멈춘 빈 탭을 새 탭으로 바꾼 뒤 한 번 더 붙는다(2026-12-12).
// 정상 연결도 PC가 바쁘면 8초쯤 걸려(2026-12-12 검토 실측) 처음 대기는 25초로 둔다.
const FIRST_CONNECT_MS = 25000;
const RETRY_CONNECT_MS = 60000;
const PROBE_MS = 3000;
const NEW_TAB_MS = 15000;
export const STUCK_MESSAGE = "위택스 전용 Chrome 탭이 응답하지 않습니다. 전용 Chrome 창에 뜬 안내·권한 창"
  + "(확장 프로그램 안내, 알림 권한 등)이나 확인 창을 직접 처리한 뒤 다시 실행하세요. "
  + "PC가 바쁘면 잠시 뒤 다시 실행하세요. "
  + "그래도 같으면 전용 Chrome 창을 모두 닫고 다시 실행하세요.";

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

/** 탭의 devtools 주소로 `1`을 계산시켜 timeout 안에 답이 오는지 본다.
 * 내장 WebSocket은 닫을 때 멈춘 탭의 응답을 기다리며 연결을 남기므로 net 소켓으로 직접 손잡고 끊는다. */
export function responds(wsUrl, timeout = PROBE_MS) {
  return new Promise(resolve => {
    let url;
    try { url = new URL(wsUrl); } catch { resolve(false); return; }
    const socket = connectSocket({host:url.hostname, port:Number(url.port) || 80});
    let buffer = Buffer.alloc(0);
    let open = false;
    const finish = ok => { clearTimeout(timer); socket.destroy(); resolve(ok); };
    const timer = setTimeout(() => finish(false), timeout);
    socket.on("error", () => finish(false));
    socket.on("close", () => finish(false));
    socket.on("connect", () => socket.write(`GET ${url.pathname} HTTP/1.1\r\nHost: ${url.host}\r\nUpgrade: websocket\r\n`
      + `Connection: Upgrade\r\nSec-WebSocket-Key: ${randomBytes(16).toString("base64")}\r\nSec-WebSocket-Version: 13\r\n\r\n`));
    socket.on("data", chunk => {
      buffer = Buffer.concat([buffer, chunk]);
      if (!open) {
        const end = buffer.indexOf("\r\n\r\n");
        if (end < 0) return;
        if (!/^HTTP\/1\.[01] 101/.test(buffer.subarray(0, end).toString())) { finish(false); return; }
        buffer = buffer.subarray(end + 4);
        open = true;
        socket.write(maskedText(JSON.stringify({id:1, method:"Runtime.evaluate", params:{expression:"1", returnByValue:true}})));
      }
      for (;;) {
        if (buffer.length < 2) return;
        let size = buffer[1] & 0x7f, offset = 2;
        if (size === 126) { if (buffer.length < 4) return; size = buffer.readUInt16BE(2); offset = 4; }
        else if (size === 127) { if (buffer.length < 10) return; size = Number(buffer.readBigUInt64BE(2)); offset = 10; }
        if (buffer.length < offset + size) return;
        const opcode = buffer[0] & 0x0f, data = buffer.subarray(offset, offset + size);
        buffer = buffer.subarray(offset + size);
        if (opcode === 0x8) { finish(false); return; }
        if (opcode === 0x1) { try { if (JSON.parse(data.toString()).id === 1) { finish(true); return; } } catch {} }
      }
    });
  });
}

function maskedText(text) {
  const data = Buffer.from(text), mask = randomBytes(4);
  const head = data.length < 126 ? Buffer.from([0x81, 0x80 | data.length])
    : data.length < 65536 ? Buffer.from([0x81, 0x80 | 126, data.length >> 8, data.length & 0xff])
      : (() => { const h = Buffer.alloc(10); h[0] = 0x81; h[1] = 0x80 | 127; h.writeBigUInt64BE(BigInt(data.length), 2); return h; })();
  return Buffer.concat([head, mask, data.map((byte, i) => byte ^ mask[i % 4])]);
}

const devtools = {
  async targets() {
    const response = await fetch(ENDPOINT + "/json/list", {signal:AbortSignal.timeout(5000)});
    return (await response.json()).filter(t => t.type === "page");
  },
  // Chrome 111부터 /json/new 는 PUT만 받는다.
  async open(url) {
    const response = await fetch(ENDPOINT + "/json/new?" + url, {method:"PUT", signal:AbortSignal.timeout(5000)});
    return response.json();
  },
  async close(id) {
    try { await fetch(ENDPOINT + "/json/close/" + id, {signal:AbortSignal.timeout(5000)}); } catch {}
  },
  responds,
};

/** 이번 고장처럼 아무 화면도 뜨지 않은 탭(제목 없음, about:blank)인가. */
export function isBlank(target) {
  return !String(target.title ?? "").trim() || ["", "about:blank"].includes(target.url ?? "");
}

/** 연결이 시간 초과일 때 빈 탭(제목 없음, about:blank)을 새 위택스 탭으로 바꾼다.
 * 화면이 뜬 탭(제목 있음)이 답하지 않으면 확인 창이 떠 있거나 PC가 바빠 늦을 뿐일 수 있어
 * (2026-12-12 검토 실측) 어떤 탭도 닫지 않고 STUCK_MESSAGE 오류로 끝낸다.
 * 빈 탭은 응답 확인 없이 바꾼다. 멈춘 빈 탭이 `1` 계산에는 가끔 답하면서도 Playwright 연결을
 * 막았고(2026-12-12 실측, 앞으로 가져와도 같음), 빈 탭은 닫아도 잃을 화면이 없다. */
export async function replaceStuckTabs(tools = devtools, newTabMs = NEW_TAB_MS) {
  let stuck, fresh;
  try {
    const targets = await tools.targets();
    for (const target of targets) {
      if (!isBlank(target) && !await tools.responds(target.webSocketDebuggerUrl ?? "")) throw new Error(STUCK_MESSAGE);
    }
    stuck = targets.filter(isBlank);
    if (!stuck.length) return;
    // 멈춘 탭이 창의 마지막 탭이면 닫을 때 창이 함께 닫히므로 새 탭을 먼저 연다.
    fresh = await tools.open(LOGIN_URL);
  } catch { throw new Error(STUCK_MESSAGE); }
  const deadline = Date.now() + newTabMs;
  while (!await tools.responds(fresh.webSocketDebuggerUrl ?? "")) {
    if (Date.now() >= deadline) {
      await tools.close(fresh.id);
      throw new Error(STUCK_MESSAGE);
    }
    await new Promise(resolve => setTimeout(resolve, 500));
  }
  for (const target of stuck) await tools.close(target.id);
}

/** 전용 Chrome에 붙는다. 응답 없는 탭 때문에 멈추면 그 탭을 새 탭으로 바꿔 한 번 더 붙는다. */
export async function connectWithRecovery(connect, tools = devtools, newTabMs = NEW_TAB_MS) {
  try { return await connect(FIRST_CONNECT_MS); }
  catch (err) { if (err?.name !== "TimeoutError") throw err; }
  await replaceStuckTabs(tools, newTabMs);
  try { return await connect(RETRY_CONNECT_MS); }
  catch (err) { throw err?.name === "TimeoutError" ? new Error(STUCK_MESSAGE) : err; }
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
        "--no-first-run","--no-default-browser-check",LOGIN_URL],
        {stdio:"ignore",detached:true,windowsHide:true});
      child.unref();
      const deadline=Date.now()+20000;
      while (!await alive()) {
        if (Date.now()>deadline) throw new Error("위택스 전용 Chrome을 열지 못했습니다.");
        await new Promise(resolve=>setTimeout(resolve,250));
      }
    }
    const browser=await connectWithRecovery(timeout=>chromium.connectOverCDP(ENDPOINT,{timeout}));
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
