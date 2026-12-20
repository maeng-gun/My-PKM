---
name: valley-lecture-noter
description: >-
  ego-browser(ego-lite)에 열려 있거나 URL로 지정된 Valley AI 연사특강 및 투자 교육 강의(/training/) 영상을
  로컬 오디오 캡처(WASAPI Process Loopback / device_loopback), faster-whisper 전사,
  선택적 수동 슬라이드(--slides-dir) RapidOCR 선별(Python 0토큰) 후
  완결형 강의노트로 재구성해 My-Wiki/000. Inbox 및 900. config/910. Attached에 저장하는 스킬입니다.
---

# Valley AI 강의노트 스킬 (`valley-lecture-noter`)

본 스킬은 **결정론적 Python 계층(토큰 0)** 과 **`agy` 추론·편집 계층**을 엄격히 분리하여 토큰 낭비 없이 Valley AI 연사특강(`valley.town/neuron-club/special-lectures/...`) 및 투자 교육 강의/아카데미(`valley.town/training/<program>/lecture/...`) 영상을 완결형 옵시디언 강의노트로 변환합니다.

> **DRM, 오디오 및 병행 실행 안내**:
> - Valley AI 영상 플레이어는 DRM 보호 콘텐츠이므로 브라우저 자동 화면 캡처(`Page.captureScreenshot`)는 기본 비활성화(`capture_screenshots: false`)되어 있습니다. DRM 우회는 절대 수행하지 않으며, **음성 전사 중심 + 선택적 수동 슬라이드(`--slides-dir`)** 방식으로 동작합니다.
> - `ego-lite`는 에이전트가 제어하는 탭을 자동 음소거하므로, 기본 모드(`playback_mode: wait_for_audio`)는 **1-클릭 재생 후 자동 녹음·종료** 방식으로 동작합니다:
>   1. `run_lecture.py`가 독립 공간에서 메타데이터만 추출·닫은 뒤 `ProcessLoopbackRecorder.exe --wait-for-audio`로 대기합니다.
>   2. `agy`는 `run_lecture.py`를 백그라운드로 띄운 뒤 사용자에게 `ego-lite` Space 0에서 **재생(▶) 버튼 1회 클릭**(배속 설정 포함)을 안내합니다. Training 강의는 시청 이력이 있으면 `00:00`으로 되감고 `자동재생`을 끄도록 안내합니다.
>   3. 소리가 감지되는 즉시 자동 녹음이 시작되며, 테스트 시간 도달 또는 영상 종료(25초 연속 무음) 시 자동 정지 → FFmpeg `1.0x` 원복 → `faster-whisper` 전사 → 청크 패키징까지 무인 완주합니다.
> - **병행 실행 및 STT 직렬화**: 이전 강의의 CPU 전사(`faster-whisper`)가 백그라운드에서 진행 중이어도 새 강의의 메타데이터 추출·오디오 녹음(Stage 1~2)·FFmpeg 변환(Stage 3A)은 병행 실행됩니다. Stage 3 STT는 CPU/RAM 경합을 방지하기 위해 `work/.stt.lock` 및 활성 프로세스 감지를 통해 자동으로 순차 대기 후 실행됩니다.

## 역할 경계 원칙 (필수)

- **Python 스크립트 담당 (0 LLM 토큰)**: `ego-browser` 탭 감지·독립 Space 재생·배속 제어, 로컬 오디오 녹음, FFmpeg `1.0x` 원복, 로컬 `faster-whisper` 전사(`wave`+`numpy` 직접 로드), 선택적 `--slides-dir` 이미지 중복 제거·`RapidOCR` 분류, 15분 단위 청크 패키징, PNG 최적화(`<= 500 KB`), 인박스 저장 및 `vault_linter.py` 감사.
- **`agy` 담당 (추론·편집 전용)**: `agent_brief.json`에 선별된 **`visual_review_slides`만**(수동 슬라이드 제공 시) `read_file`로 열어 표·차트 수치를 정독하고, `chunks/chunk_NN.md`를 완결형 강의노트(`note_draft.md`)로 재구성.

---

## 실행 절차 (4단계)

### Step 1. 결정론적 수집 · 전사 · 청크 패키징 (`run_lecture.py`)
프로젝트 루트(`My-PKM`)에서 가상환경 파이썬으로 단 1회 실행합니다.

```powershell
# 열린 ego-browser 특강 탭 자동 감지 실행
.\.venv\Scripts\python.exe .agents/skills/valley_lecture_noter/scripts/run_lecture.py

# URL 직접 지정 (+ 선택적 수동 슬라이드 이미지 폴더)
.\.venv\Scripts\python.exe .agents/skills/valley_lecture_noter/scripts/run_lecture.py --url "<DETAIL_URL>" --slides-dir "<SLIDES_FOLDER>"

# 스모크 테스트 (앞 3분)
.\.venv\Scripts\python.exe .agents/skills/valley_lecture_noter/scripts/run_lecture.py --test-seconds 180

# 녹음 이후 단계만 재개 (전사/슬라이드/청크 재실행)
.\.venv\Scripts\python.exe .agents/skills/valley_lecture_noter/scripts/run_lecture.py --resume ".agents/skills/valley_lecture_noter/work/<lecture_id>"

# 다중 파트 연속 녹음(자동재생 ON) + 이전 파트 1.0x 오디오 자동 병합 후 일괄 전사
.\.venv\Scripts\python.exe .agents/skills/valley_lecture_noter/scripts/run_lecture.py --url "<DETAIL_URL>" --work-id "<merged_id>" --title-override "<과정명 — 1~3부 통합>" --duration-override 2700 --stop-on-silence-sec 35 --prepend-audio "<part1_audio_1x_16k.wav>"
```

- 로그인 만료(`AUTH_REQUIRED`) 시 즉시 중단하고 사용자에게 `ego-browser` 수동 로그인을 요청합니다.
- 중복 감지 시(`exit code 5`) 기존 노트 경로를 사용자에게 안내하고 종료합니다(재생성 요청 시에만 `--force`).
- **목록/카탈로그 페이지**(`/neuron-club/special-lectures`, `/training`, `/training/<program>`)일 경우(`exit code 4`) 출력된 강의·프로그램 목록을 사용자에게 보여주고 선택받습니다(`--pick-latest`로 최신 강의 즉시 선택 가능).
- **Training 메타데이터 지원**: `valley.town/training/<program>/lecture/<id>` 페이지에서는 `course_title`, `lecture_title`, `description`(영상 소개), `supplement`(보충 설명 챕터 타임스탬프)가 자동으로 `agent_brief.json`에 포함됩니다.
- **주의**: 녹음 중 `ego-lite` 브라우저 볼륨을 소프트웨어 음소거하면 무음이 녹음됩니다(물리 스피커 볼륨만 낮추면 정상 녹음).

### Step 2. 선별 핵심 슬라이드 시각 검수 (`read_file`)
`run_lecture.py`가 출력한 `BRIEF_JSON` 경로(`work/<lecture_id>/agent_brief.json`)를 읽고, `visual_review_slides`에 포함된 **차트·재무제표·복합 도표 PNG만** `read_file`로 열람합니다.
- 텍스트 위주 `text_slide` 이미지는 OCR 결과가 이미 `chunk_NN.md`에 들어 있으므로 중복 열람하지 않습니다.
- 본문에 실제 이미지로 임베드할 가치가 있는 핵심 도표 슬라이드 ID/파일명(`slide_NNN_MMmSSs.png`)만 선별합니다.

### Step 3. 완결형 강의노트 재구성 (`note_draft.md`)
각 `chunks/chunk_NN.md`를 순서대로 읽고 `work/<lecture_id>/note_draft.md`에 아래 구조로 작성합니다.

- **프론트매터 금지**: `My-Wiki/000. Inbox/` 규격에 따라 **YAML 프론트매터를 절대 작성하지 않고** 본문 상단 메타 헤더만 기록합니다(프론트매터 부여는 추후 `pkm-manager` 컴파일 단계에 위임).
- **제거 대상**: 구어체 추임새("어...", "이제", "사실은"), 의미 없는 반복, 마이크 테스트·진행 잡담.
- **보존 대상**: 강사의 핵심 논지, 논리 전개 과정, 구체적 수치·연도·기업명·재무지표, 비유·사례, Q&A 질의응답.
- **슬라이드 통합**: 텍스트 장표 수치는 본문 문장·GFM 표로 녹여내고, 선별한 핵심 도표 PNG는 `![[slide_NNN_MMmSSs.png]]`와 `*▲ [슬라이드 N] 캡션*`으로 적재적소에 임베드합니다.

권장 문서 템플릿 (연사특강):
```markdown
# 밸리AI 연사특강 ({YYYY-MM-DD}) : {강의 제목}

- **강사**: {강사명}
- **게시일**: {YYYY-MM-DD}
- **영상길이**: {HH:MM:SS}
- **원문링크**: {source_url}
- **출처**: Valley AI 연사특강 시리즈
```

권장 문서 템플릿 (트레이닝 `/training/`):
```markdown
# 밸리AI 트레이닝 ({과정명}) : {강의 제목}

- **과정**: {과정명}
- **강사**: {강사명}
- **기준일**: {YYYY-MM-DD}
- **영상길이**: {HH:MM:SS}
- **원문링크**: {source_url}
- **출처**: Valley AI 아카데미 ({과정명})
```
(트레이닝 강의는 `agent_brief.json`의 `description` 및 `supplement` 챕터 구성을 섹션 목차에 적극 반영합니다.)

공통 본문 구조:
```markdown
---

## Executive Summary
- 핵심 논지 3~5개 요약

## 목차
1. ...

## 1. {주제 섹션}
(타임스탬프 구간을 반영해 구어체를 문어체/개조식 혼합의 완결형 강의노트로 재구성)

## Q&A 및 질의응답
(해당 시)

## 핵심 시사점 및 체크포인트
- ...
```

### Step 4. 최종 내보내기 · 시각 검수 · 모듈화 종료 (Handoff)
```powershell
.\.venv\Scripts\python.exe .agents/skills/valley_lecture_noter/scripts/obsidian_exporter.py --work-dir ".agents/skills/valley_lecture_noter/work/<lecture_id>"
```

1. 출력 JSON의 `optimized_images`(500 KB 이하)에 저장된 `900. config/910. Attached/.../*.png`를 `read_file`로 직접 시각 검수합니다.
2. 출력 JSON의 `linter.returncode`가 정상인지 확인합니다.
3. 사용자에게 생성된 `000. Inbox/` 노트 경로, 첨부 슬라이드 수, 녹음/전사 소요 시간(RTF) 요약을 보고합니다.
4. **중요**: 본 스킬은 수집·노트 생성 전용이므로 결과 보고 후 **`pkm-manager` 등 후속 컴파일 스킬을 임의로 호출하지 말고 대기 종료**합니다.
