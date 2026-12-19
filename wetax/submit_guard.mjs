// 제출 계열 단추 잠금(안전장치 1, 2026-12-18). 판정 규칙은 Python과 같은 submit_guard/rules.json 하나를 읽는다.
// 프로그램은 제출 계열 단추·제출 확인 창을 누르지 않는다. 푸는 길은 사용자 전용 Windows 확인 창(Python
// `python -m submit_guard ask`)에서 사용자가 「예」를 누르는 것뿐이다. AI는 그 창의 「예」를 누르지 않는다.
import { readFileSync } from "node:fs";
import { spawn } from "node:child_process";

const RULES = JSON.parse(readFileSync(new URL("../submit_guard/rules.json", import.meta.url), "utf8"));
const SUBMIT_DIALOG = new RegExp(RULES.submit_dialog_pattern);
const ALLOWED_DIALOG = new RegExp(RULES.allowed_dialog_pattern);
const compact = text => String(text ?? "").replace(/\s+/g, "");

export class SubmitBlocked extends Error {
  constructor(message) { super(message); this.name = "SubmitBlocked"; }
}

export function isSubmitLabel(label) {
  const text = compact(label);
  if (!text || RULES.allowed_labels.includes(text)) return false;
  return RULES.submit_words.some(word => text.includes(word));
}

export function isSubmitDialog(message) {
  const text = compact(message);
  if (!text || ALLOWED_DIALOG.test(text)) return false;
  return SUBMIT_DIALOG.test(text);
}

export function isSubmitClick(label, box = "") {
  if (isSubmitLabel(label)) return true;
  const button = compact(label).toLowerCase();
  if (box && RULES.dialog_buttons.includes(button) && isSubmitDialog(box)) {
    return !(compact(box).includes(RULES.warning_dialog_text) && button === RULES.warning_dialog_safe_button);
  }
  return false;
}

export function blockedMessage(what) {
  return `「${compact(what).slice(0, 40) || "제출"}」는 제출 계열이라 프로그램이 누르지 않습니다. ` +
    "제출은 사용자가 Chrome 화면에서 직접 합니다. (AI·자동 작업은 여기서 멈추고 보고합니다.)";
}

// 누를 요소의 글자와 그 요소가 든 창의 글자. Python submit_guard.playwright_lock.LABEL_JS와 같다.
export const LABEL_JS = e => {
  const pick = v => (v == null ? "" : String(v));
  const own = [e.innerText, e.value, e.getAttribute && e.getAttribute("title"),
    e.getAttribute && e.getAttribute("aria-label"), e.getAttribute && e.getAttribute("alt")]
    .map(pick).filter(Boolean).join(" ");
  if (["dscert", "cxsignIfr"].includes(window.name)) return ["", ""];  // 인증서 선택창: 로그인 서명은 허용
  const box = e.closest && e.closest("[id$='_wframe'], .w2popup_window, .w2group, [role='dialog'], .ui-dialog, dialog");
  return [own, box ? pick(box.innerText) : ""];
};

// 사용자 전용 Windows 확인 창을 Python으로 띄운다. 「예」(종료 코드 0)만 참이다. 실행하지 못하면 거짓(막는 쪽).
export function askUser(config, what, details = [], deps = {}) {
  const spawnFn = deps.spawn ?? spawn;
  return new Promise(resolve => {
    let child;
    try {
      child = spawnFn(config.python_executable, ["-m", "submit_guard", "ask"], {
        cwd: config.repo_root, windowsHide: true,
        env: { ...process.env, PYTHONIOENCODING: "utf-8" }, stdio: ["pipe", "ignore", "ignore"],
      });
    } catch { resolve(false); return; }
    child.on("error", () => resolve(false));
    child.on("close", code => resolve(code === 0));
    try { child.stdin?.end(JSON.stringify({ what, details })); } catch { resolve(false); }
  });
}
