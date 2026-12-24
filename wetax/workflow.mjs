// 화면 판단은 관찰한 DOM에 한정한다. 알 수 없는 상태를 신고 성공으로 바꾸지 않는다.
export const UPLOAD_URL = "https://www.wetax.go.kr/etr/lit/b0703/B070301M10.do";
export const VALIDATION_PATH = "/etr/lit/b0703/B070301M11.do";
export const RESULT_PATH = "/etr/lit/b0703/B070301M12.do";

// 멈춘 까닭(message)만 담는다. 제출했는지와 다시 진행해도 되는지는 여기서 말하지 않는다: 끝에서 한 곳(runtime.mjs closeStopped)이 정한다.
// hint는 제출하지 않은 것을 확인했을 때만 덧붙이는 안내, unsure는 제출됐을 수 있는 단계, screen은 화면을 "keep"(그대로 둠)·
// "leave"(보내는 중이 아닌 것이 확실해 업로드 화면으로 옮김) 가운데 정할 때 쓴다.
export class Stopped extends Error {
  constructor(message, { hint = "", unsure = false, screen = "" } = {}) {
    super(message);
    Object.assign(this, { name: "Stopped", hint, unsure, screen });
  }
}

export function validationRows(view) {
  if (!view.title?.replace(/\s/g, "").includes("신고서식검증이완료되었습니다.")) {
    throw new Stopped(view.title?.includes("오류") ? "위택스 서식검증 오류입니다. 화면의 오류자료를 확인하세요." : "위택스 검증이 완료되지 않았습니다.");
  }
  if (view.total > 1 || view.morePages) {  // 보이는 것은 한 줄이어도 다른 신고가 함께 제출될 수 있다
    const seen = [view.total > 1 && `목록에 전체 ${view.total}건`, view.morePages && "다음 쪽 번호가 있음"].filter(Boolean).join(", ");
    throw new Stopped(`위택스 신고 목록이 한 건보다 많아 보입니다(${seen}).`);
  }
  if (!view.submitVisible || view.errorVisible || view.rows.length !== 1) {
    throw new Stopped("오류 없는 단일 신고 목록을 확인하지 못했습니다.");
  }
  const cells = view.rows[0];
  if (cells.length !== 6 || cells[0] !== "1") throw new Stopped("위택스 제출 목록 구조가 달라졌습니다.");
  const why = unreadable(cells);
  if (why) throw new Stopped(`${why} 신고 파일과 견줄 수 없습니다.`, { hint: "위택스 화면에서 확인하고 직접 신고하세요." });
  return [{ jurisdiction: cells[1], name: cells[2], year: cells[3], due_date: cells[4], payable: Number(cells[5].replaceAll(",", "")) }];
}

// 목록의 칸을 읽지 못한 까닭. 다 읽었으면 빈 문자열.
function unreadable([, , name, year, due, amount]) {
  if (/^([-−–△▲]\s*\d[\d,]*|\(\s*\d[\d,]*\s*\))\s*원?$/.test(amount)) {
    return `납부예정금액이 음수(환급)로 나옵니다(화면 「${amount}」). 이 프로그램은 환급 신고를 다루지 않습니다.`;
  }
  const bad = [["성명", name, /./], ["귀속연도", year, /^\d{4}$/], ["납기일", due, /^\d{4}-\d{2}-\d{2}$/],
    ["납부예정금액", amount, /^\d[\d,]*$/]].filter(([, shown, form]) => !form.test(shown));
  return bad.map(([what, shown]) => /^[-−–\s]*$/.test(shown) ? `「${what}」 칸이 비어 있습니다.` :
    `「${what}」 칸의 글을 읽지 못했습니다(화면 「${shown}」).`).join(" ");
}

export function assertPending(state, { sha256, marker, rows, pathname }) {
  if (state.status !== "validated" || state.sha256 !== sha256 || marker !== state.marker ||
      pathname !== VALIDATION_PATH || JSON.stringify(rows) !== JSON.stringify(state.rows)) {
    throw new Stopped("검증한 파일 또는 위택스 화면이 변경되었습니다.");
  }
}

export function assertNotSubmitted(history, sha256) {
  if (["submitting", "submitted", "submission_unknown"].includes(history?.[sha256]?.status)) {
    if (history[sha256].status === "submitting") throw new Error("이 파일은 제출 단계에서 멈춰 제출 여부를 모릅니다. 위택스 신고내역에서 접수됐는지 확인하세요. 접수되지 않은 것을 확인했으면 신고 창에서 「확인 필요 풀기」를 고르거나 py -m wetax.conversion release <신고파일>로 풀고 다시 진행합니다. 자동 재제출하지 않습니다.");
    throw new Error("이 파일은 제출했거나 접수 여부가 불명확합니다. 위택스 신고내역을 확인하세요. 자동 재제출하지 않습니다.");
  }
}

// 온전한 값으로만 찾는다. 「가상인」을 「가상인수」에서, 「1,000」을 「21,000」이나 「1,000,000」에서 찾지 않는다.
const hasName = (body, name) => new RegExp(`(?<!\\p{L})${name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?!\\p{L})`, "u").test(body);
const hasAmount = (body, amount) => new RegExp(`(?<![\\d,.-])${amount}(?!\\d|[,.]\\d)`).test(body);

export function classifyResult(pathname, body, rows = []) {
  if (pathname !== RESULT_PATH) return "submission_unknown";
  // 2026-10-23 실제 제출 화면: 접수번호 없이 완료 문구와 제출한 행(성명·납부예정금액)만 보인다.
  const row = rows.length === 1 ? rows[0] : null;
  if (row && /회계파일신고가\s*정상적으로\s*완료되었습니다/.test(body) && hasName(body, row.name) &&
      hasAmount(body, row.payable.toLocaleString("en-US")) && !/(실패|오류)/.test(body.split("신고내역")[0])) return "submitted";
  // M12 경로는 공개 화면 스크립트에서 확인. 완료 문구와 접수번호는 실제 제출 전 미검증이다.
  if (/(신고|제출|접수).{0,12}(완료|성공|정상)|(정상적으로).{0,12}(신고|제출|접수)/s.test(body) &&
      /(접수번호|신고번호|전자납부번호)\s*[:：]?\s*\d[\d-]{9,}/.test(body) && !/(제출|신고|접수).{0,10}(실패|불가|오류)/s.test(body)) return "submitted";
  return "submission_unknown";
}

// 신고 파일과 위택스 신고 목록의 한 줄을 견준다. 검증만 하기·사용자 제출·자동 제출이 모두 쓴다. 성명·납부예정금액·귀속연도
// 가운데 하나라도 다르거나 읽지 못하면 멈춘다(2026-12-24, 그 전에는 사용자 제출에서 성명이 다를 때만 멈췄다). 목록에는
// 주민등록번호 칸이 없어, 성명이 가려져 있으면 사람을 가를 근거가 없다.
export const COMPARE_STEP = "STEP 파일·화면 대조";  // 「STEP 제출」 문구를 넣지 않는다(신고 창이 그 문구로 제출 뒤 취소를 경고한다)
const MASKS = "*○〇◯●";  // 화면이 성명 일부를 가릴 때 쓰는 글자(전각 ＊는 NFKC로 *가 된다)
const plainName = name => String(name ?? "").normalize("NFKC").toLowerCase().replace(/\s/g, "");
export function compareOwner(owner, screenName) {
  // 전각·반각, 영문 대소문자, 띄어쓰기 차이는 무시한다. 「외 1명」처럼 덧붙은 글자는 다름이다.
  const file = [...plainName(owner)];
  const screen = [...plainName(screenName)];
  let verdict = "같음";
  let reason = "";
  if (!file.length) { verdict = "확인 못 함"; reason = "신고 파일에서 성명을 읽지 못함"; }
  else if (!/[\p{L}\p{N}]/u.test(screen.join(""))) { verdict = "확인 못 함"; reason = "화면에서 성명을 읽지 못함"; }
  else if (screen.some(ch => MASKS.includes(ch))) {
    const clash = screen.length === file.length && screen.some((shown, i) => !MASKS.includes(shown) && shown !== file[i]);
    verdict = clash ? "다름" : "확인 못 함";
    reason = "화면의 성명이 가려져 있음";
  } else if (file.join("") !== screen.join("")) verdict = "다름";
  const shown = verdict === "같음" ? verdict :
    verdict === "다름" ? "★ 다름 ★ 제출 단추를 누르기 전에 확인하세요" :
    `확인 못 함(${reason}). Chrome 화면에서 직접 확인하세요`;
  const line = `대조 성명: 파일 「${file.length ? String(owner).trim() : "못 읽음"}」 / 화면 「${String(screenName ?? "").trim() || "못 읽음"}」 → ${shown}`;
  const why = verdict === "같음" ? "" : verdict === "다름" ?
    `신고 파일의 신고인(${String(owner).trim()})과 위택스 신고 목록의 성명(${String(screenName).trim()})이 다릅니다.` :
    `신고 파일과 위택스 신고 목록의 성명이 같은지 확인하지 못했습니다(${reason}).`;
  return { verdict, line, stop: why };
}

export const MISMATCH_HINT = "신고 파일을 확인하세요. 홈택스 신고가 이미 접수됐으면 다시 하지 말고 위택스만 다시 진행하세요.";

// file은 wetax.conversion.configuration이 .Y13에서 읽은 owner·payable(03 합계 줄 납부할 세액)·year(02 귀속연도)다.
export function compareFiling(file, row) {
  const name = compareOwner(file.owner, row.name);
  const lines = [name.line];
  const whys = [name.stop];
  const value = (what, subject, mine, shown) => {
    const verdict = !mine || !shown ? "확인 못 함" : mine === shown ? "같음" : "다름";
    const text = verdict === "다름" ? "★ 다름 ★ 제출 단추를 누르기 전에 확인하세요" : verdict;
    lines.push(`대조 ${what}: 파일 ${mine || "못 읽음"} / 화면 ${shown || "못 읽음"} → ${text}`);
    if (verdict === "다름") whys.push(`${subject} 다릅니다(신고 파일 ${mine}, 화면 ${shown}).`);
    if (verdict === "확인 못 함") whys.push(`${subject} 같은지 확인하지 못했습니다.`);
  };
  const won = amount => Number.isSafeInteger(amount) ? `${amount.toLocaleString("en-US")}원` : "";
  value("납부예정금액", "납부예정금액이", won(file.payable), won(row.payable));
  value("귀속연도", "귀속연도가", file.year ? `${file.year}년` : "", row.year ? `${row.year}년` : "");
  const found = whys.filter(Boolean);
  return { lines, stop: found.join(" ") };
}
