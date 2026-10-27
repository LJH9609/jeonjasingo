"""파일명변경기 전용 Python으로 실행해 PDF의 추천 파일명을 JSON 한 줄로 낸다."""
import importlib.util
import json
import sys
from pathlib import Path

app = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("pdf_renamer", app / "pdf파일명변경기.py")
module = importlib.util.module_from_spec(spec)
sys.modules["pdf_renamer"] = module  # dataclass가 모듈을 찾는다
spec.loader.exec_module(module)
item = module.analyze(Path(sys.argv[2]), module.load_keywords(), module.load_rules())
# 납부서는 「납부일 표시」를 켠다: 분납 두 장이 이름으로 구별되고 납부기한이 보인다(2026-10-23 사용자 요청).
print(json.dumps({"name": item.filename(include_due_date=True), "error": item.error}, ensure_ascii=False))
