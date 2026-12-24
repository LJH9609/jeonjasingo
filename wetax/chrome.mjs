// 실제 실행용 Chrome 연결(Playwright launchPersistentContext, 디버그 포트 없음).
// 검증/제출 로직은 Ego Lite와 runtime.mjs를 함께 사용한다.
import { chromium } from "playwright-core";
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

export class ChromePage {
  constructor(page) {
    this.raw = page;
    this.label = "p1";
    this.dialog = null;
    this._dialogHandler = null;
    this.submitApproved = false;  // 사용자가 확인 창에서 「예」를 누른 동안만 참(approveSubmit)
    this.waiting = new Set();  // 위택스 화면이 보내고 아직 답을 받지 못한 요청(xhr·fetch)
    page.on("request", request => {
      const host = new URL(request.url()).hostname;
      if (["xhr", "fetch"].includes(request.resourceType()) && /(^|\.)wetax\.go\.kr$/.test(host)) this.waiting.add(request);
    });
    page.on("requestfinished", request => this.waiting.delete(request));
    page.on("requestfailed", request => this.waiting.delete(request));
    page.on("framenavigated", frame => { if (!frame.parentFrame()) this.waiting.clear(); });  // 떠난 화면의 요청
    page.on("dialog", dialog => {
      if (this._dialogHandler) {
        this._dialogHandler(dialog);
        return;
      }
      this.dialog = dialog;
    });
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
  // 주소는 경로만 준다(인수에는 개인정보가 있을 수 있다).
  pendingRequests() { return [...this.waiting].map(request => new URL(request.url()).pathname); }
  async info() { return { dialog: this.dialog ? { type: this.dialog.type(), message: this.dialog.message() } : null }; }
  async acceptDialog() {
    if (!this.dialog) return false;
    if (isSubmitDialog(this.dialog.message()) && !this.submitApproved) throw new SubmitBlocked(blockedMessage(this.dialog.message()));
    const dialog = this.dialog;
    this.dialog = null;
    await dialog.accept();
    if (this.pendingClick) await this.pendingClick;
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
