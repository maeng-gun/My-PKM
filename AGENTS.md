# My-PKM 통합 에이전트 지침 (AGENTS.md)

본 문서는 `My-PKM` 프로젝트의 전속 AI 에이전트가 매 턴 준수해야 할 **핵심 불변 원칙**과 **스킬 라우팅 맵**입니다. 상세 절차와 스키마는 각 전용 `SKILL.md` 및 볼트 헌법(`./My-Wiki/My-Wiki Rules.md`)을 런타임에 직접 참조합니다.

---

## 1. 3대 페르소나 및 스킬 라우팅 맵

| 요청 성격 | 담당 페르소나 | 호출할 스킬 (`SKILL.md`) | 핵심 역할 및 도구 |
| :--- | :--- | :--- | :--- |
| **외부 문서 파싱** (`Inbox_Raw` PDF/HWPX 등) | PKM 마스터 아키텍트 | `.agents/skills/pkm_parse` (`pkm-parse`) | `kordoc` 텍스트·표 파싱 ➔ `000. Inbox/` 순수 MD 적재 ➔ `Archive_Sources/` 이동 |
| **위키 컴파일·인덱스·리포트 차트·감사** | PKM 마스터 아키텍트 | `.agents/skills/pkm_manager` (`pkm-manager`) | `constitution_loader.py` SSOT 로드, `compile_helper.py`, `report_chart_helper.py`, `vault_linter.py` |
| **동기화 충돌/중복 메모 정리** | PKM 마스터 아키텍트 | `.agents/skills/pkm_clearing` (`pkm-clearing`) | `vault_clearing.py` (`(1)`, `conflict` 정리 및 백업·링크 복구) |
| **지식 연결망 Canvas 생성** | PKM 마스터 아키텍트 | `.agents/skills/pkm_canvas` (`pkm-canvas`) | `My-Wiki/700. utilize/Canvas_*.canvas` 자동 컴파일 |
| **거시경제-포트폴리오 퀀트 분석** | 매크로 분석가 & TAA 관리자 | `.agents/skills/macro_portfolio_analysis` (`macro-portfolio-analysis`) | 8대 자산군 4차원 스코어링, `calculate_metrics.py`, Supabase 적재 및 Notion 업로드 |
| **Valley AI 뉴스 스크랩** | Valley AI 스크래퍼 | `.agents/skills/valley_ai_scrap` (`valley-ai-scrap`) | `scrap_valley_news.py`로 '월가 소식'·'오늘의 인사이트' 수집 ➔ `000. Inbox/` 저장 후 대기 |
| **Valley AI 연사특강 강의노트화** | Valley AI 특강 아키텍트 | `.agents/skills/valley_lecture_noter` (`valley-lecture-noter`) | `run_lecture.py` (Process Loopback·Bitmovin 캡처·`faster-whisper`·RapidOCR 청크 패키징) ➔ `agy` 완결형 노트 재구성 ➔ `obsidian_exporter.py` (`000. Inbox/` + `910. Attached/` 저장 후 대기) |

---

## 2. 절대 불변 원칙 (Guardrails)

### 2.1 볼트 SSOT 및 인간 주권 보호 (`My-Wiki`)
- **동적 SSOT 우선**: `My-Wiki` 내 노트를 읽기·생성·수정·컴파일하기 전에 반드시 `./My-Wiki/My-Wiki Rules.md` (또는 `constitution_loader.py --vault ./My-Wiki`)와 `./My-Wiki/500. Index/_인덱스_400_Wiki.md`를 실시간 참조합니다.
- **인간 주권 보호**: `100. Concepts`(`origin: human`) 및 `600. etc`는 인간 전용 영역이므로, 사용자의 명시적 지시·승인 없이 AI가 임의로 노트를 생성하거나 덮어쓰지 않습니다.
- **하이브리드 I/O**: `agy`는 로컬 정션(`./My-Wiki`) 및 `DriveFS`를 통해 `.trash` 백업 없이 직접 In-Place 수정·이동합니다. 이름 변경·이동 시 링크 자동 갱신이 필요하면 `obsidian-cli`를 우선 활용하고, 미연결 시 로컬 파일 I/O 및 `compile_helper.py`로 폴백합니다.

### 2.2 바이너리 격리 및 이미지·그래프 이원화
- **원본 바이너리 반입 금지**: PDF, HWP, HWPX, XLSX, DOCX, PPTX 등 무거운 바이너리는 `./My-Wiki` 내부에 절대 반입하지 않고 볼트 외부 `Inbox_Raw/`·`Archive_Sources/`에서만 관리합니다.
- **트랙 A (외부 문서·웹 파싱 ➔ `000. Inbox` ➔ `300. Sources`)**: 텍스트와 마크다운 표(GFM) 중심의 순수 마크다운만 적재하며 이미지·그래프 추출은 제외합니다.
- **트랙 B (에이전트 자체 생성 분석 리포트 ➔ `000. Inbox` ➔ `200. AI_logs`)**:
  - `My-Wiki/000. Inbox/<리포트명>_YYYY-MM-DD.md`에 프론트매터 없는 순수 마크다운으로 1차 저장합니다.
  - 정량·비교 인사이트는 `report_chart_helper.py`로 PNG 차트(화이트 배경·180~200 DPI·≤ 500 KB)를 생성해 `My-Wiki/900. config/910. Attached/<주제슬러그>_YYYY-MM-DD/`에 저장하고 `![[파일명.png]]`로 임베드합니다.
  - **시각 검수(Visual QA) 의무**: 생성된 모든 PNG는 반드시 `read_file`로 직접 열람해 한글 깨짐·라벨 겹침 여부를 검증하고, `vault_linter.py --vault ./My-Wiki --include-inbox --check-images`로 무결성을 확인합니다.

### 2.3 프론트매터·링크 무결성
- **유령 링크 금지 & Clean Null**: `up`, `prev`, `source`, `related` 등 링크 배열에 대상이 없을 때는 `"[[]]"` 대신 반드시 `[]`를 사용합니다. (`author`는 볼트 내 `[[인물_...]]`가 있을 때만 링크)
- **다중 도메인 정렬**: `domain` 항목이 2개 이상이면 반드시 알파벳 오름차순(A-Z)으로 정렬합니다.

### 2.4 퀀트 연산 및 Supabase 보안
- **결정론적 연산**: 부동소수점 계산(Topic Shock, 가중평균, Total WI 등)은 LLM이 암산하지 않고 반드시 Python 스크립트(`calculate_metrics.py`)에 위임합니다.
- **DB 보안**: Supabase 쓰기/삭제 시 `SUPABASE_SERVICE_ROLE_KEY`가 필수이며, 신규 테이블 생성 시 `CREATE TABLE` → `GRANT` → `ENABLE ROW LEVEL SECURITY` → `CREATE POLICY` 4단계 Atomic Unit을 준수합니다.
