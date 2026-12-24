// 실제 실행용 Chrome 연결(Playwright launchPersistentContext, 디버그 포트 없음).
// 검증/제출 로직은 Ego Lite와 runtime.mjs를 함께 사용한다.
import { chromium } from "playwright-core";
import { randomUUID } from "node:crypto";
import { spawn } from "node:child_process";
import { mkdir, access } from "node:fs/promises";
import { join } from "node:path";
import { askUser, blockedMessage, isSubmitClick, isSubmitDialog, LABEL_JS, SubmitBlocked } from "./submit_guard.mjs";

export const LOGIN_URL = "https://www.wetax.go.kr/login.do";
export const HEADLESS_BLOCKED_MESSAGE = "화면 모드 전체 검증이 끝나지 않아 헤드리스 실행을 허용하지 않습니다.";
export const PROFILE_LOCKED_MESSAGE =
  "위택스 전용 Chrome 프로필이 이미 사용 중이거나 실행하지 못했습니다. "
  + "열려 있는 위택스 전용 Chrome 창을 모두 닫은 뒤 다시 실행하세요.";
export const INSTALL_DIALOG_MESSAGE =
  "위택스 보안프로그램 설치 안내 알림이 떠서 자동 로그인을 멈췄습니다. "
  + "설치 페이지로 이동하지 않았습니다. 보안프로그램 설치 상태와 Chrome 「기기에 있는 앱」 권한을 확인하세요.";

const INSTALL_DIALOG_PATTERNS = [
  "설치페이지로이동",
  "인증서프로그램설치",
  "보안프로그램설치",
  "프로그램설치페이지",
  "설치가필요",
  "설치후이용",
  "설치하시기",
  "보안모듈설치",
  "미설치",
];

const CERT_REJECTED_PATTERNS = [
  "비밀번호가 틀",
  "비밀번호가 일치하지",
  "비밀번호가 올바르지",
  "비밀번호가 잘못",
  "비밀번호를 잘못",
  "비밀번호가 맞지 않",
  "비밀번호 불일치",
  "틀린 비밀번호",
  "잘못된 비밀번호",
  "올바르지 않은 비밀번호",
  "일치하지 않",
  "암호가 틀",
  "암호가 일치하지",
  "암호가 올바르지",
  "암호가 잘못",
  "암호를 잘못",
  "암호가 맞지 않",
  "암호 불일치",
  "틀린 암호",
  "잘못된 암호",
  "올바르지 않은 암호",
  "인증서 로그인에 실패",
];

const CERT_ERROR_NOTICE_RE = /(?:비밀번호|암호)\s*오류(?!\s*시)/;

export function classifyLoginDialog(message) {
  const normalized = String(message ?? "").trim().replace(/\s+/g, " ");
  if (!normalized) return "notice";
  const compact = normalized.replace(/\s+/g, "");
  if (INSTALL_DIALOG_PATTERNS.some(pattern => compact.includes(pattern))) return "install";
  if (CERT_REJECTED_PATTERNS.some(pattern => normalized.includes(pattern)) || CERT_ERROR_NOTICE_RE.test(normalized)) {
    return "rejected";
  }
  return "notice";
}

export function profileDir(config = {}) {
  if (config?.profile_dir) return config.profile_dir;
  return join(process.env.LOCALAPPDATA || "", "yangdoseoksa", "wetax-chrome");
}

export function launchOptions() {
  // 지방세 프로그램과 동일하게 디버그 포트 없이 설치된 Chrome을 직접 실행한다(6·9차 실측).
  return {
    channel: "chrome",
    headless: false,
    args: ["--start-maximized"],
    viewport: null,
  };
}

function isProfileLockError(err) {
  const text = String(err?.message || err || "").toLowerCase();
  return [
    "processsingleton",
    "singletonlock",
    "user data directory is already in use",
    "target page, context or browser has been closed",
    "browser has been closed",
    "exitcode=21",
  ].some(marker => text.includes(marker));
}

// 떠나는 화면을 갈아치우는 주 화면의 문서 요청. 아이프레임이 아직 없으면 frame()이 오류를 낸다.
function isMainNavigation(request) {
  try { return !!request.isNavigationRequest?.() && !request.frame().parentFrame(); }
  catch { return false; }
}
const withoutHash = url => String(url).split("#")[0];

// 자동 제출의 누름을 화면 안에서 지킨다(2026-12-24 독립 검토). 화면이 대조한 그대로일 때만 그 단추 요소를 돌려주고, 그 단추가
// 눌리는 순간 다시 읽어 다르면 누름을 막는다. 한 번만 통과시킨다. 통과·막음은 signal로 알린다(확인 창이 뜨면 화면을 읽을 수 없다).
const PRESS_SIGNAL = "yangdoseoksaPressed";
const WATCH_PRESS = (read, { selector, expected, key, signal }) => {
  const found = document.querySelectorAll(selector);
  const now = () => JSON.stringify({ ...read(), elsewhere: "" });
  if (found.length !== 1 || now() !== expected || typeof window[signal] !== "function") return null;
  const button = found[0];
  const tell = window[signal];
  let done = false;
  const check = event => {
    if (!event.composedPath().includes(button)) return;
    if (done || !button.isConnected || now() !== expected) {
      event.stopImmediatePropagation();
      event.preventDefault();
      if (!done) tell(`${key} blocked`);
      done = true;
    } else if (event.type === "click") {
      done = true;
      tell(`${key} pressed`);
    }
  };
  for (const type of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) window.addEventListener(type, check, true);
  return button;
};

// 화면이 열릴 때부터 「제출」 단추가 눌리는 것을 지켜본다(누가 눌렀든). 누른 순간의 목록을 함께 알린다. 막지는 않는다.
const WATCH_SUBMIT = (read, { selector, signal }) => {
  const mark = Symbol.for(signal);
  if (window[mark]) return;
  window[mark] = true;
  window.addEventListener("click", event => {
    if (!event.composedPath().some(node => node.matches?.(selector))) return;
    let shown = null;
    try { shown = read(); } catch {}
    window[signal]?.(`click ${JSON.stringify(shown)}`);
  }, true);
};
const noSubmit = () => ({ clicks: [], answered: 0, asks: 0, accepted: 0, presses: [], sent: false, result: false, tab: false });

export class ChromePage {
  constructor(page) {
    this.raw = page;
    this.label = "p1";
    this.dialog = null;
    this._dialogHandler = null;
    this.submitApproved = false;  // 사용자가 확인 창에서 「예」를 누른 동안만 참(approveSubmit)
    this.dialogs = 0;  // 지금까지 뜬 창의 수
    // 검증 화면을 연 때부터(watchSubmit) 본 제출의 낌새: 「제출」 단추가 눌림, 확인 창이 뜸, 「확인」을 받음, 제출 요청이 나감, 결과 화면
    this.seen = noSubmit();
    this.paths = null;
    this.listed = false;  // 「다음」 뒤 검증 화면이 열렸다. 그 전에 다른 주소를 거치는 요청은 제출이 아니다(제출할 목록이 아직 없다)
    this.said = [];  // 누름을 지키는 화면 스크립트(WATCH_PRESS)가 알린 것
    this.armed = null;
    this.waiting = new Set();  // 위택스 화면이 보내고 아직 답을 받지 못한 요청(xhr·fetch와 주 화면의 문서)
    this.nav = null;  // 주 화면을 새 문서로 바꾸는 요청. arrived는 그 답이 와서 곧 바뀌는 때
    page.on("request", request => {
      const host = new URL(request.url()).hostname;
      const nav = isMainNavigation(request);
      if (nav) {
        this.nav = { request, arrived: false };
        const path = new URL(request.url()).pathname;
        if (this.paths && (path === this.paths.result || (this.listed && request.method() !== "GET" && !this.paths.own.includes(path)))) this.seen.sent = true;
      }
      if ((nav || ["xhr", "fetch"].includes(request.resourceType())) && /(^|\.)wetax\.go\.kr$/.test(host)) this.waiting.add(request);
    });
    page.on("response", response => {
      if (!this.nav || response.request() !== this.nav.request) return;
      const status = response.status();  // 화면을 바꾸지 않는 답: 다른 주소로 보냄, 내용 없음, 내려받기
      this.nav.arrived = !(status >= 300 && status < 400) && ![204, 205].includes(status) &&
        !/attachment/i.test(response.headers()["content-disposition"] ?? "");
    });
    page.on("requestfinished", request => this.waiting.delete(request));
    page.on("requestfailed", request => this.waiting.delete(request));
    // 떠난 화면의 요청은 잊는다. 이 사건은 같은 문서 안의 주소 변경(replaceState·#)에도 오므로 새 문서일 때만 한다(2026-12-24).
    page.on("framenavigated", frame => {
      if (!frame.parentFrame() && this.paths) {
        const path = URL.parse(frame.url())?.pathname;
        if (path === this.paths.list) this.listed = true;
        if (path === this.paths.result) this.seen.result = true;
      }
      if (frame.parentFrame() || !this.nav?.arrived || withoutHash(frame.url()) !== withoutHash(this.nav.request.url())) return;
      this.nav = null;
      this.dialog = null;  // 떠난 화면의 창은 남지 않는다
      this.waiting.clear();  // 새 문서가 보내는 요청은 이 뒤에 온다
    });
    page.on("dialog", dialog => {
      this.dialogs++;
      if (this._dialogHandler) {
        this._dialogHandler(dialog);
        return;
      }
      this.dialog = dialog;
      if (["confirm", "prompt"].includes(dialog.type())) this.seen.asks++;
    });
  }
  // 이때부터 제출의 낌새를 본다. own은 프로그램이 스스로 오가는 화면의 경로, list는 검증 화면, result는 결과 화면의
  // 경로다. 새 탭에서 검증·결과 화면을 연 것도 본다(누름은 볼 수 없어 제출됐을 수 있는 것으로 친다).
  async watchSubmit(selector, read, { own, list, result }) {
    await this.listen();
    const script = `(${WATCH_SUBMIT})(${read}, ${JSON.stringify({ selector, signal: PRESS_SIGNAL })})`;
    await this.raw.addInitScript({ content: script });
    await this.raw.evaluate(script);
    this.seen = noSubmit();
    this.paths = { own, list, result };
    this.listed = URL.parse(this.raw.url())?.pathname === list;
    this.raw.context().on("page", tab => tab.on("framenavigated", frame => {
      if (!frame.parentFrame() && [list, result].includes(URL.parse(frame.url())?.pathname)) this.seen.tab = true;
    }));
  }
  // 본 낌새. 하나라도 있으면 제출됐을 수 있다.
  submitSigns() {
    const { clicks, asks, accepted, sent, result, tab } = this.seen;
    return [clicks.length && "「제출」 단추가 눌림", asks && (accepted ? "확인 창에서 「확인」을 누름" : "확인 창이 뜸"),
      sent && "제출 요청이 나감", result && "결과 화면으로 감", tab && "새 탭에서 신고 화면을 엶"].filter(Boolean);
  }
  // 사용자가 실제로 냈다고 볼 때(제출을 묻는 창에 확인을 누름, 요청이 나감, 결과 화면). 로그인 연장 같은 창은 세지 않는다.
  submitted() { return this.seen.presses.length > 0 || this.seen.sent || this.seen.result; }
  // 지금 보내는 중일 수 있어 화면을 옮기면 안 되는 때. 단추를 눌렀는데 확인 창이 아직 없으면 묻지 않고 보내는 화면일 수 있다.
  submitting() { return !!this.dialog || !!this.seen.accepted || this.submitted() || this.seen.clicks.length > this.seen.asks; }
  // 낸 누름마다 그 순간의 화면(view)과 그때 답을 기다리던 요청의 수(waiting). 취소한 누름은 빠진다.
  submittedPresses() { return this.seen.presses.length ? this.seen.presses : this.seen.clicks.slice(-1); }
  blocked() { return !!this.dialog; }  // 창이 떠 있으면 화면이 답하지 않는다
  closed() { return !!this.raw.isClosed?.(); }
  // 화면 스크립트가 보내는 알림을 받는다(확인 창이 뜨면 화면을 읽을 수 없어 바로 보내게 한다)
  async listen() {
    if (this.watching) return;
    await this.raw.exposeBinding(PRESS_SIGNAL, (_source, said) => {
      if (!said.startsWith("click ")) this.said.push(said);
      else this.seen.clicks.push({ view: JSON.parse(said.slice(6)), waiting: this.waiting.size });
    });
    this.watching = true;
  }
  // 사용자가 창을 직접 닫은 것을 안다(Playwright는 알려 주지 않는다). 못 붙으면 뜬 창이 그대로 있는 것으로 남는다(더 멈추는 쪽).
  async watchDialogs() {
    try {
      const cdp = await this.raw.context().newCDPSession(this.raw);
      let type = "", message = "";
      cdp.on("Page.javascriptDialogOpening", event => { ({ type, message } = event); });
      cdp.on("Page.javascriptDialogClosed", event => {
        this.dialog = null;
        if (!["confirm", "prompt"].includes(type)) return;
        const { clicks } = this.seen;
        const pressed = clicks.length > this.seen.answered;  // 앞 창 뒤에 「제출」을 눌러 뜬 창이면 글이 달라도 제출이다
        this.seen.answered = clicks.length;
        if (!event.result) return;
        this.seen.accepted++;
        if (pressed || isSubmitDialog(message)) this.seen.presses.push(clicks.at(-1) ?? { view: null, waiting: 0 });
      });
      await cdp.send("Page.enable");
    } catch {}
  }
  setDialogHandler(handler) {
    this._dialogHandler = handler;
    if (handler) this.dialog = null;
  }
  url() { return this.raw.url(); }
  goto(...args) { return this.raw.goto(...args); }
  evaluate(...args) { return this.raw.evaluate(...args); }
  waitForSelector(...args) { return this.raw.waitForSelector(...args); }
  waitForFunction(...args) { return this.raw.waitForFunction(...args); }
  waitForURL(...args) { return this.raw.waitForURL(...args); }
  waitForLoadState(...args) { return this.raw.waitForLoadState(...args); }
  setInputFiles(selector, files) { return this.raw.locator(selector).setInputFiles(files); }
  // 제출 계열 단추·확인 창은 사용자 확인 없이 누르지 않는다(2026-12-18). 글자를 못 읽으면 누르지 않는다.
  async guard(selector) {
    let label;
    try { label = await this.raw.locator(selector).evaluate(LABEL_JS); }
    catch { throw new SubmitBlocked("누를 요소의 글자를 읽지 못해 누르지 않았습니다(제출 단추일 수 있어 막습니다)."); }
    const [own, box] = Array.isArray(label) ? label : ["", ""];
    if (isSubmitClick(own, box) && !this.submitApproved) throw new SubmitBlocked(blockedMessage(own));
  }
  async approveSubmit(config, what, details = [], deps = {}) {
    this.submitApproved = await askUser(config, what, details, deps);
    return this.submitApproved;
  }
  endSubmit() { this.submitApproved = false; }
  async click(selector) {
    await this.guard(selector);
    let heard;
    const dialogEvent = new Promise(resolve => { heard = dialog => resolve(dialog); });
    this.raw.once("dialog", heard);
    const clicking = this.raw.locator(selector).click();
    try {
      await Promise.race([clicking, dialogEvent]);
      this.pendingClick = clicking;
      clicking.catch(() => {});
      return this.dialog ? { dialog: { type: this.dialog.type(), message: this.dialog.message() } } : {};
    } finally { this.raw.off("dialog", heard); }
  }
  // 화면이 대조한 expected(read()의 JSON) 그대로일 때만 그 단추를 잡아 둔다. 거짓이면 누르지 않는다.
  async armSubmit(selector, read, expected) {
    this.armed = null;
    await this.guard(selector);
    await this.listen();
    const key = randomUUID();
    const found = await this.raw.evaluateHandle(
      `(${WATCH_PRESS})(${read}, ${JSON.stringify({ selector, expected, key, signal: PRESS_SIGNAL })})`);
    const button = found.asElement();
    if (button) this.armed = { button, key };
    return !!button;
  }
  // 잡아 둔 그 요소만 한 번 누른다. 화면이 바뀌어 요소가 사라졌으면 새 화면의 단추로 넘어가지 않고 failed가 된다.
  async pressSubmit(timeout = 10000) {
    const { button, key } = this.armed ?? {};
    this.armed = null;
    if (!button || !this.submitApproved) throw new SubmitBlocked(blockedMessage("제출"));
    const said = what => this.said.includes(`${key} ${what}`);
    let heard;
    let failed = false;
    const dialogEvent = new Promise(resolve => { heard = resolve; });
    this.raw.once("dialog", heard);
    const clicking = button.click({ timeout }).catch(() => { failed = true; });
    this.pendingClick = clicking;
    try { await Promise.race([clicking, dialogEvent]); }
    finally { this.raw.off("dialog", heard); }
    for (let i = 0; i < 20 && !failed && !said("pressed") && !said("blocked"); i++) await sleep(50);  // 알림이 창보다 늦게 올 수 있다
    return { pressed: said("pressed"), blocked: said("blocked"), failed, ...(await this.info()) };
  }
  // 주소는 경로만 준다(인수에는 개인정보가 있을 수 있다).
  pendingRequests() { return [...this.waiting].map(request => new URL(request.url()).pathname); }
  async info() { return { dialog: this.dialog ? { type: this.dialog.type(), message: this.dialog.message() } : null,
    dialogs: this.dialogs }; }
  async acceptDialog() {
    if (!this.dialog) return false;
    if (isSubmitDialog(this.dialog.message()) && !this.submitApproved) throw new SubmitBlocked(blockedMessage(this.dialog.message()));
    const dialog = this.dialog;
    this.dialog = null;
    await dialog.accept();
    // 누름은 화면의 처리가 끝나야 끝난다. 그 사이 다른 창(거절 알림 등)이 뜨면 기다리지 않는다
    let done = !this.pendingClick;
    this.pendingClick?.finally(() => { done = true; }).catch(() => {});
    while (!done && !this.dialog) await sleep(20);
    if (!this.dialog) await this.pendingClick;
    return true;
  }
}

async function isCancelled(cancelFile) {
  if (!cancelFile) return false;
  try {
    await access(cancelFile);
    return true;
  } catch (err) {
    if (err?.code === "ENOENT") return false;
    throw err;
  }
}

async function isLoggedIn(page) {
  return page.evaluate(() =>
    [...document.querySelectorAll("a,button")].some(
      e => e.textContent.trim() === "로그아웃" && e.getClientRects().length,
    ));
}

async function closePopups(page) {
  try {
    await page.evaluate(() => {
      const re = /오늘\s*하루\s*그만\s*보기/;
      for (const el of document.querySelectorAll("label, span, a, button")) {
        if (re.test(el.textContent || "") && el.offsetParent !== null) el.click();
      }
      for (const el of document.querySelectorAll("a, button")) {
        if (/^\s*닫기\s*$/.test(el.textContent || "") && el.offsetParent !== null) el.click();
      }
    });
  } catch {}
}

function formatHelperError(code, lines) {
  const joined = lines.join("\n");
  const errorLine = [...lines].reverse().find(line => line.startsWith("ERROR "));
  const errorMsg = errorLine ? errorLine.slice(6).trim() : "";
  if (code === 4 || joined.includes("AUTH_BLOCKED")) {
    return errorMsg || "공동인증서 비밀번호가 직전 로그인에서 거절되어 잠금 방지 중입니다. 「자동 로그인 설정」에서 비밀번호를 확인한 뒤 다시 저장하세요.";
  }
  if (code === 3 || joined.includes("NEED_LOGIN")) {
    return "위택스 자동 로그인 설정이 없습니다. 「자동 로그인 설정」에서 공동인증서 정보를 먼저 등록하세요.";
  }
  if (errorMsg) return errorMsg;
  return "위택스 자동 로그인을 완료하지 못했습니다. 「자동 로그인 설정」과 Chrome의 인증 안내를 확인하세요.";
}

function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

export const chromeDriver = {
  async connect(config, _state = null, deps = {}) {
    if (config.headless) throw new Error(HEADLESS_BLOCKED_MESSAGE);
    const profile = profileDir(config);
    await mkdir(profile, { recursive: true });
    const browserEngine = deps.chromium ?? chromium;
    let context;
    try {
      context = await browserEngine.launchPersistentContext(profile, launchOptions());
    } catch (err) {
      if (isProfileLockError(err)) throw new Error(PROFILE_LOCKED_MESSAGE);
      throw err;
    }
    let closed = false;
    context.on?.("close", () => { closed = true; });
    const pages = context.pages?.() ?? [];
    const candidates = pages.filter(p => String(p.url?.() || "").startsWith("https://www.wetax.go.kr/"));
    const raw = candidates.at(-1) ?? pages[0] ?? await context.newPage();
    const page = new ChromePage(raw);
    await page.watchDialogs();
    const pollMs = deps.pollMs ?? 500;
    return {
      spaceId: "chrome:persistent",
      page: () => page,
      async handOff(reason = "") {
        // 「Chrome 위택스 로그인 창」(open)이나 수동 로그인 인계 시 창을 바로 닫지 않고 사용자가 닫거나 취소할 때까지 기다린다.
        if (config.action !== "open" && reason !== "login") return;
        while (!closed) {
          if (await isCancelled(config.cancel_file)) break;
          await sleep(pollMs);
        }
      },
      async close() {
        if (closed) return;
        closed = true;
        try { await context.close?.(); } catch {}
      },
    };
  },

  async login(config, page = null, deps = {}) {
    if (!page) throw new Error("위택스 Chrome 페이지가 열려 있지 않습니다.");
    if (await isLoggedIn(page)) return;
    if (!String(await page.url() || "").startsWith(LOGIN_URL)) {
      await page.goto(LOGIN_URL);
    }
    await closePopups(page);
    if (await isLoggedIn(page)) return;

    const spawnFn = deps.spawn ?? spawn;
    const pollMs = deps.pollMs ?? 200;
    const timeoutMs = deps.timeoutMs ?? 60000;
    const signTimeoutSec = Math.max(5, Math.ceil((deps.signTimeoutMs ?? 30000) / 1000));

    const child = spawnFn(
      config.python_executable,
      ["-u", "-m", "wetax.login", "native-sign", "--timeout", String(signTimeoutSec)],
      {
        cwd: config.repo_root,
        windowsHide: true,
        env: { ...process.env, PYTHONIOENCODING: "utf-8" },
        stdio: ["pipe", "pipe", "pipe"],
      },
    );

    const lines = [];
    let buffer = "";
    let ready = false;
    let signed = false;
    let exited = false;
    let exitCode = null;
    let resolveExit;
    const exitPromise = new Promise(resolve => { resolveExit = resolve; });

    const consume = chunk => {
      buffer += String(chunk);
      for (;;) {
        const idx = buffer.indexOf("\n");
        if (idx < 0) break;
        const line = buffer.slice(0, idx).replace(/\r$/, "");
        buffer = buffer.slice(idx + 1);
        if (!line) continue;
        lines.push(line);
        if (line === "READY") ready = true;
        if (line === "SIGNED") signed = true;
      }
    };

    child.stdout?.on("data", consume);
    child.on("close", code => {
      if (buffer.trim()) {
        const last = buffer.trim();
        lines.push(last);
        if (last === "READY") ready = true;
        if (last === "SIGNED") signed = true;
      }
      exited = true;
      exitCode = code ?? 1;
      resolveExit(exitCode);
    });
    child.on("error", () => {
      exited = true;
      exitCode = 1;
      resolveExit(1);
    });

    const sendCommand = async cmd => {
      if (exited) return;
      try {
        child.stdin?.write(`${cmd}\n`);
        child.stdin?.end();
      } catch {}
      await Promise.race([exitPromise, sleep(3000)]);
    };

    let installError = "";
    let rejectedError = "";
    let postSignError = "";

    const handleDialog = dialog => {
      const msg = typeof dialog.message === "function" ? dialog.message() : String(dialog.message || "");
      const kind = classifyLoginDialog(msg);
      if (kind === "install") {
        installError = INSTALL_DIALOG_MESSAGE;
        Promise.resolve(dialog.dismiss?.()).catch(() => {});
        return;
      }
      if (kind === "rejected") {
        rejectedError = "인증서 비밀번호 오류 알림이 발생해 멈췄습니다. Chrome 안내를 확인하세요. 비밀번호를 재시도하지 않습니다.";
        Promise.resolve(dialog.dismiss?.()).catch(() => {});
        return;
      }
      if (isSubmitDialog(msg)) {  // 로그인 중 제출을 묻는 창은 받지 않는다(2026-12-18)
        postSignError = "로그인 중 제출을 묻는 창이 떠서 받지 않고 멈췄습니다. Chrome 화면을 확인하세요.";
        Promise.resolve(dialog.dismiss?.()).catch(() => {});
        return;
      }
      if (!signed) {
        Promise.resolve(dialog.accept ? dialog.accept() : dialog.dismiss?.()).catch(() => {});
        return;
      }
      postSignError = "인증 중 알림이 발생해 멈췄습니다. Chrome 안내를 확인하세요. 비밀번호를 재시도하지 않습니다.";
      Promise.resolve(dialog.dismiss?.()).catch(() => {});
    };

    page.setDialogHandler(handleDialog);
    try {
      // 1) 금고·pywinauto 사전 확인(READY) 대기 — 미등록(3)·잠김(4)이면 로그인 버튼을 누르기 전에 멈춘다.
      const readyDeadline = Date.now() + Math.min(timeoutMs, 15000);
      while (!ready && !exited && Date.now() < readyDeadline) {
        if (await isCancelled(config.cancel_file)) {
          await sendCommand("ABORT");
          throw new Error("취소했습니다. 제출 이후라면 위택스 신고내역에서 접수 여부를 확인하세요.");
        }
        await sleep(Math.min(pollMs, 50));
      }
      if (!ready) {
        if (!exited) {
          await sendCommand("ABORT");
          throw new Error("위택스 로그인 도우미가 응답하지 않았습니다. Python 실행 환경을 확인하세요.");
        }
        throw new Error(formatHelperError(exitCode, lines));
      }

      // 2) 공동인증서 로그인 버튼 클릭
      const buttons = page.raw.locator("#btnCertLogin:visible, #btnBzCertLogin:visible");
      if (await buttons.count() !== 1) {
        await sendCommand("ABORT");
        throw new Error("위택스 공동인증서 로그인 버튼을 한 개로 확인하지 못했습니다.");
      }
      await buttons.first().click();

      if (installError) {
        await sendCommand("ABORT");
        throw new Error(installError);
      }

      // 3) Python 도우미에 네이티브 인증서 창 대기·입력 신호 전달
      child.stdin?.write("SIGN\n");

      // 4) 로그인 완료·거절·설치 알림·취소를 함께 감시한다.
      const deadline = Date.now() + timeoutMs;
      while (Date.now() < deadline) {
        if (await isCancelled(config.cancel_file)) {
          await sendCommand("ABORT");
          throw new Error("취소했습니다. 제출 이후라면 위택스 신고내역에서 접수 여부를 확인하세요.");
        }
        if (installError) {
          await sendCommand("ABORT");
          throw new Error(installError);
        }
        if (rejectedError) {
          await sendCommand(signed ? "REJECTED" : "ABORT");
          throw new Error(rejectedError);
        }
        if (postSignError) {
          await sendCommand("ABORT");
          throw new Error(postSignError);
        }
        if (exited) {
          throw new Error(formatHelperError(exitCode, lines));
        }
        if (await isLoggedIn(page)) {
          await sendCommand(signed ? "OK" : "ABORT");
          return;
        }
        await sleep(pollMs);
      }
      await sendCommand("ABORT");
      throw new Error("위택스 자동 로그인 완료를 확인하지 못했습니다. 보안프로그램·인증서 선택·추가 인증을 Chrome에서 확인하세요.");
    } finally {
      page.setDialogHandler(null);
      if (!exited) {
        try { child.stdin?.end(); } catch {}
        try { child.kill?.(); } catch {}
      }
    }
  },
};
