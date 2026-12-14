"""앱에서 Ego Lite 명령을 실행할 준비. 인증정보는 받거나 저장하지 않는다."""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from . import browser as wetax_browser


RUNTIME = Path(__file__).with_name("runtime.mjs")


def command(config: dict, work_dir: Path) -> list[str]:
    """QProcess가 직접 ego-browser를 실행한다. 셸을 거치지 않으며 매 실행 파일을 새로 만든다."""
    backend = config.get("browser", "ego")
    if backend == "ego" and config.get("action") in ("run", "submit"):
        raise ValueError("Ego Lite는 검증 전용입니다. 실제 제출은 Chrome을 사용하세요.")
    executable = shutil.which("node" if backend == "chrome" else "ego-browser")
    if not executable:
        raise RuntimeError("Chrome 실행용 Node.js 또는 검증용 Ego Lite를 찾지 못했습니다.")
    if backend == "chrome" and not (RUNTIME.parent / "node_modules/playwright-core/package.json").is_file():
        raise RuntimeError("Chrome 실행 의존성이 없습니다. npm ci --prefix wetax 를 실행하세요.")
    payload = dict(config)
    if backend == "chrome":
        payload["python_executable"] = wetax_browser.resolve_python(payload.get("python_executable"))
    work_dir.mkdir(parents=True, exist_ok=True)
    round_dir = Path(tempfile.mkdtemp(prefix="round-", dir=work_dir))
    config_path = round_dir / "input.json"
    config_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    entry = round_dir / "entry.mjs"
    entry.write_text(
        'const fs = await import("node:fs/promises");\n'
        f"const config = JSON.parse(await fs.readFile({json.dumps(str(config_path))}, 'utf8'));\n"
        f"const {{ run }} = await import({json.dumps(RUNTIME.as_uri())});\n"
        + (f"const {{ chromeDriver }} = await import({json.dumps(RUNTIME.with_name('chrome.mjs').as_uri())});\n"
         "await run(config, message => console.log(message), chromeDriver);\n"
         "await new Promise(resolve => process.stdout.write('', resolve));\nprocess.exit(0);\n"
         if backend == "chrome" else "await run(config, message => console.log(message));\n"), encoding="utf-8",
    )
    if backend == "chrome":
        return [executable, str(entry)]
    return [executable, "nodejs", "-e", f"await import({json.dumps(entry.as_uri())})"]
