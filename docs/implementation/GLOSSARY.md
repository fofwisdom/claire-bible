# 용어집 (`docs/implementation/GLOSSARY.md`)

이 문서는 Claire Bible의 표준 용어와 그 코드·저장소 식별자를 정의한다. 메인테이너, 협력자, 에이전트는 문서 작성, 코드 구현, API 모델링, 소통에서 이 문서의 이름과 의미를 쓴다.

---

## 1. 지식 코어 및 데이터 모델 용어 (Knowledge Core & Data Models)

문서의 라이프사이클과 지식 추출 단계에서 사용되는 핵심 데이터 단위의 표준 정의이다.

```text
[원문 (Raw Content)] : 외부에서 수집된 미가공 원본 텍스트 (Layer 2 아티팩트 보관)
  │
  ├── [문서 (Document)] : 메타데이터, 원문, 초록, 상세, 엔티티를 포괄하는 최상위 지식 단위
  │     │
  │     ├── [초록 (Summary)] : 1~3문장 순수 평문 에그제큐티브 서머리 (검색·카드·호버용)
  │     │
  │     └── [상세 (Detail)] : 독자가 원문 없이도 맥락을 이해하도록 재구성한 다단락 가독 본문
  │           └── [정리본 (Rendition)] : 정리본 템플릿(기본·간결·학술) 하나로 만든 상세 하나 (설계 확정, §1.13)
  │
  └── [온톨로지 (Ontology)]
        ├── [엔티티 (Entity)] / [노드 (Node)] : 개념, 인물, 기술 등의 지식 실체 및 그래프 정점
        └── [관계 (Relation)] / [링크 (Link / Edge)] : 실체 간의 유향 온톨로지 명제 및 그래프 간선
```

### 1.1. 원문 (Raw Content / `raw_text`)
- **정의**: 웹 스크래핑, PDF 파싱, 자막/STT 전사, 로컬 파일 등 외부 입력원으로부터 수집기(Fetcher)가 인입한 순수 미가공 텍스트.
- **저장소**: SQLite `documents.raw_text`, Layer 2 영구 아티팩트(`data/raw/artifacts/<doc_id>.txt.zst` 또는 `.txt.gz`).
- **불변 원칙 (무손실 재생산성)**:
  - 향후 LLM 모델이 변경되거나 프롬프트 엔진이 고도화되었을 때, 원격 네트워크 재수집 없이도 원문 그대로 재추출(`reextract`) 및 재렌더링할 수 있는 불변의 근거 자산이다.
- **적재 정책**:
  - 기본 적재 시에는 시스템 보호를 위해 사전 설정된 글자 수 예산(`budget`)에 따라 안전 절단될 수 있다.
  - 무절단 모드(`full_content=True`) 적용 시에는 글자 수 상한 없이 원문 100%를 보존하며,
- **원문 메타데이터 (Raw Metadata / `rawmeta`)**:
  - **정의**: 웹 응답 헤더, PDF 스트림 속성, 로컬 파일 시스템 메타데이터 등 외부 원천에서 미가공 상태로 인입되는 비검증 부가 속성 (예: HTTP Content-Type, PDF Producer, DTP 작성자 계정, 파일 크기 등).
  - **취급 원칙**: 시스템이나 온톨로지 추출 엔진이 교차 검증하지 않은 미가공 원천 정보이므로, 정본 지식으로 취급하거나 문서 본문에 임의로 주입하지 않는다.

### 1.2. 문서 (Document / `doc_id`, `documents`)
- **정의**: 고유 식별자(`doc_id`), 원본 출처(URL), 시스템 적재 메타데이터(`docmeta`), 원문, 초록, 상세, 온톨로지 추출 결과를 총괄하는 최상위 지식 자산 단위.
- **저장소**: 단일 SQLite `documents` 테이블 (Schema v14, `kb_id` 파티셔닝).
- **식별 체계**: `doc_<hash>` 또는 `doc_<uuid>` 형태의 유일한 식별자.
- **적재 메타데이터 (Document Ingestion Metadata / `docmeta` / `Document.meta`)**:
  - **정의**: 파이프라인이 원문을 수집·가공·적재(Ingestion & Processing)할 때 기록한 시스템 처리 및 실행 이력(Provenance: `focus`, `pdf_parser_used`, `pdf_parser_fallback`, `raw_truncated`, `stt` 등).
  - **경계 원칙**: `docmeta`는 외부 미가공 메타데이터(`rawmeta`)가 아니며, 원 저작물의 서지 정보(저자, 발행기관 등)는 `docmeta`에 혼입하지 않고 오직 온톨로지 지식 그래프의 전유물로 환원하여 관리한다.

### 1.3. 초록 (Summary / `documents.summary`, `ExtractionResult.summary`)
- **옛 이름**: 2026-11-25 전에는 "요약"이라고 불렀다. 문서의 이 항목을 "요약"이라고 쓰지 않는다. 검색 답변의 요약(`/search`, AI 지식 요약), 내용 경고의 요약, 화면이나 정책의 요약은 다른 개념이며 "요약"으로 남는다. 영어 이름과 코드 식별자는 `summary`이다. 카탈로그와 프롬프트는 바뀌었고(`extract-v13`, `src/claire/extract/prompts.py::PROMPT_VERSION`), 다른 문서의 본문에는 옛 이름이 남아 있다.
- **정의**: LLM이 원문의 핵심 명제, 주장, 결론을 간결하게 압축하여 추출한 에그제큐티브 서머리(Executive Summary).
- **작성 규칙**:
  - **순수 평문(Plain Text)**: AsciiDoc이나 마크다운 서식(`==`, `**`, `[NOTE]`, 표 등)이 일체 배제되어야 한다.
  - **분량 및 문체**: 1~3문장 분량의 명확한 한국어 서술체 문어체(`~한다`, `~이다`).
  - **괄호 없음**: 초록에는 괄호 표현을 쓰지 않는다. 원어, 약어, 예, 수치는 문장의 일부로 쓰거나 뺀다(`extract-v13`, 프롬프트 규칙). 초록이 아닌 글(상세, 관찰, 핵심 주장, 검색 답변, 조사 보고서, 발표 자료)은 설명 괄호를 앞말과 한 칸 띄어 쓴다.
  - **이니셜·고유명사 통제**: 초록에서 정식 명칭과 이니셜을 혼용하지 않고 이니셜만 일관되게 쓴다. 제목에 정식 명칭·약어가 이미 드러났거나 널리 알려진 약어만 단독 사용하고, 제목에 없는 필수 낯선 이니셜은 괄호 없이 1~2단어의 한국어 역할어를 붙여 서술하며, 비핵심 약어·세부 구성요소명·규격 번호는 한국어 일반어로 풀어 쓰거나 생략한다(`extract-v19`, 프롬프트 규칙).
- **주요 용도**: 하이브리드 검색 인덱싱, 그래프 뷰 노드 호버 툴팁, 좌측 문서 목록 카드, 텔레그램 알림.
- **무결성 가드레일 (`SummaryQualityGuard`)**:
  - 빈 문자열, `[mock]` 접두사, 본문 앞부분 단순 200자 슬라이싱 대체(Silent Mock Fallback)는 엄격히 결손으로 간주한다.
  - 검증 실패 시 해당 문서는 불완전(`partial=1`) 상태로 격리되며 자동 초록 재생성 큐(`refresh_queue`)로 회수된다.

### 1.4. 상세 (Detail: Rendered Detail, Compiled HTML, Detail View)
'상세'는 사용 맥락(데이터 모델, 렌더링 파이프라인, 사용자 인터페이스)에 따라 다음 세 가지 의미로 엄밀히 구분된다.

1. **가독 상세 본문 (Rendered Detail / `documents.detail`)**:
   - **정의**: 사용자가 긴 원문을 직접 읽지 않아도 문서의 핵심 맥락, 배경, 세부 논리를 완전하게 파악할 수 있도록 LLM이 가독성 높게 문어체로 재구성한 본문.
   - **분량 및 형식**: 단순 요약이 아닌 여러 단락(A4 1~4장 분량)으로 구성되며, 마크다운(`md`) 또는 AsciiDoc(`adoc`) 포맷으로 영속화된다.
   - **핵심 특징**: 본문은 정리본 템플릿 하나로 만든다(설계 단계 E3a부터). `documents.detail`은 대표 정리본(템플릿 `standard`, 기본)의 본문이며, 원문 표를 쓰지 않고 핵심 수치만 문장으로 쓴다. 원문 표는 학술 정리본(`academic`)이 보존한다(§1.13). E3 이전에 만든 본문은 템플릿 이전 프롬프트(학술과 같은 문안)로 만들었고, 정리본 기본으로 기록한다(템플릿 판 `pre-template`).
   - **화면 이름**: 코드와 저장소에서 "상세"는 저장된 본문(`documents.detail`)의 이름이다. 정리본 적재(E3)부터 화면의 본문 절 이름은 "정리본"이다. 정리본 템플릿의 이름으로 "상세"는 쓰지 않는다: 본문 자체가 상세이기 때문이다.
   - **절단 섹션 작성 배제 원칙**: 원문이 수집 과정에서 절단된 경우, 잘려나간 불완전한 문단이나 조항에 대한 환각(Hallucination) 생성을 방지하기 위해 온전히 보존된 섹션까지만 상세 본문으로 작성한다.
2. **사전 컴파일 상세 (Compiled Detail HTML / `documents.detail_html`)**:
   - **정의**: 클라이언트의 실시간 파싱 부하를 없애고 일관된 뷰를 즉각 렌더링하기 위해, `documents.detail` 텍스트를 AOT(Ahead-of-Time) 방식으로 사전 컴파일한 안전한 HTML 코드.
3. **상세 조회 뷰 (Detail View / `GET /document`, UI 우측 `#panel`)**:
   - **정의**: 웹 API 및 UI 화면 관점에서, 특정 문서의 원본 출처 및 적재 메타데이터(`docmeta`), 초록(`summary`), 가독 본문(`detail`), 그리고 연결된 지식 노드(`nodes`)를 종합하여 제공하는 응답 및 뷰 패널. (서지 정보는 온톨로지 지식 노드를 통해 탐색됨)

### 1.5. 엔티티 (Entity) 및 노드 (Node)
- **엔티티 (Entity / `entities` 테이블)**:
  - **정의**: 문서 본문에서 온톨로지 규칙에 따라 추출된 도메인 개념, 인물, 기술, 기관, 법령, 사건 등의 지식 실체.
  - **속성**: 고유 식별자(`id`), 정규화된 이름(`norm_name`), 타입(`type`), 관찰/주장 목록(`observations`), 출처 문서 ID(`sources`), 표준 온톨로지 외 임시 등록 여부(`provisional`).
  - **정본 명제 투영**: 스키마 v66부터 각 관찰 문장은 `propositions`(`predicate = 'observation'`, `object_entity_id IS NULL`)와 `proposition_evidence`에 출처·구간·근거 span과 함께 저장되며, `entities.observations`는 호환 투영으로 유지된다(§1.16).
- **노드 (Node / Graph Node)**:
  - **정의**: 엔티티가 지식 그래프(Knowledge Graph)의 위상 공간(Topology) 상에서 시각화된 정점(Vertex).
  - **속성**: 노드 크기, 색상, 좌표, 중심성(Centrality), 사용자 클릭 시 펼쳐지는 지식 패널 인터랙션을 담당.
- **사용 규칙**:
  - 지식 항목 자체를 말할 때는 항상 **엔티티**라고 쓴다: 관리, 대표 레이블 변경, 종합, 조사, 공유, 찾지 못함, 문서에서 추출된 항목.
  - **노드**는 그래프 화면의 점을 조작하는 말에만 쓴다: 노드를 클릭한다, 두 노드 사이 경로, 표시할 노드의 최소 관계 수.
  - **그래프**는 한 지식 베이스의 엔티티와 관계 전체이며, 그것을 그려 보여 주는 화면의 이름이다.
  - "지식 노드", "개념 노드", "개체"는 쓰지 않는다(항상 **엔티티**).

### 1.6. 관계 (Relation) 및 링크 / 엣지 (Link / Edge)
- **관계 (Relation / `relations` 테이블)**:
  - **정의**: 두 엔티티 사이의 의미적 연결을 표현하는 유향 온톨로지 술어 명제(예: `A -(depends_on)-> B`).
  - **속성**: `source_id`, `target_id`, `type`, `confidence`, `provisional`, `origin`(`asserted`·`rule_inferred`·`cross_linked`), `rule_id`, `valid_from`, `valid_to`, `recorded_at`, `superseded_at`.
  - **정본 명제 투영**: 다중 출처·시간 구간을 가진 유향 관계는 `propositions`와 `proposition_evidence`가 정본이며, `relations`는 활성 요약 간선 투영을 유지한다(§1.16).
- **링크 / 엣지 (Link / Edge)**:
  - **정의**: 지식 그래프 상에서 두 노드를 시각적으로 연결하는 선이자 그래프 네트워크의 간선. 단언 명제는 실선, 규칙 추론(`rule_inferred`) 또는 임시 관계(`provisional`)는 점선(`dashes`)으로 그린다.
- **사용 규칙**: 엔티티 사이의 서술은 항상 **관계**라고 쓴다(관계 수, 관계순, 관계 없음). **링크**는 그래프 화면의 선에만 쓴다. 이 뜻으로 "연결"은 쓰지 않는다.

### 1.7. 지식 베이스 (Knowledge Base / `kb_id`)
- **정의**: 상이한 도메인의 지식이 단일 지식 베이스에 혼합되어 RAG 검색 정밀도가 저하되거나 그래프가 오염되는 것을 방지하기 위한 논리적 완전 격리 단위. 계정마다 하나인 **개인 지식 베이스**와 소유자가 없는 **공유 지식 베이스**가 있다.
- **구성**: 고유 시퀀스 번호(`seq`), 지식 베이스 식별자(`id`/`kb_id`), 표시 라벨, 설명, 아이콘, 공개 여부, GA4 측정 ID, 계정(`account_id`), 외부 번호(`number`), 명시 지식 유형(`knowledge_type`, 공유 지식 베이스만), 실효 지식 유형(`effective_knowledge_type`, `real` 또는 `fictional`), 파티셔닝(단일 `data/claire.db` 내 `kb_id` 컬럼 분리).
- **옛 이름**: `claire.db` v27 전에는 지식 베이스를 "테마"라고 불렀다. 지식 베이스를 "테마"라고 쓰지 않는다.

### 1.8. 볼트 (Vault / `vault/`, 영구 제거됨)
- **정의**: 과거 SQLite DB 정본을 Obsidian 등 외부 마크다운 에디터에서 열람할 수 있도록 단방향(export-only)으로 투영했던 파일시스템 저장소. 현재는 볼트 서브시스템 및 마크다운 파일 동기화가 영구 제거되어 비활성화/폐기되었다.

### 1.9. 테마 (Theme / `themes`)
- **정의**: 같은 주제의 지식 베이스의 묶음. 테마마다 지식 유형(`real` 또는 `fictional`)이 하나 있다. 테마 판정이 지식 베이스를 테마에 넣고, 서버 관리자가 조정한다. 공유 지식 베이스는 자기 지식 유형의 테마에만 들어간다. 개인 지식 베이스는 지식 유형이 없고 두 유형의 테마에 들어갈 수 있다: `real` 테마는 `fictional`이 아닌 엔티티와 명제를 읽고, `fictional` 테마는 `fictional` 엔티티와 명제를 읽는다([`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](../design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md) §10, `src/claire/store/themes.py::fits_theme`).
- **구성**: 외부 번호(`number`), 라벨, 설명, 지식 유형(`knowledge_type`), 상태(`state`), 이 서버의 멤버(`theme_knowledge_bases`), 다른 서버의 멤버(`theme_remote_knowledge_bases`).

### 1.10. 지식 유형 (Knowledge Type / `knowledge_type` · `effective_knowledge_type`)
- **정의**: 지식이 현실 세계의 지식(`real`, **현실**, Real world)인지 지어낸 세계의 지식(`fictional`, **허구**, Fiction)인지를 나타내는 값이다. 단위(엔티티, 관찰, 관계, 명제)마다 세계관 `real`, `fictional`, 또는 **미판정**(`NULL`)이 있다. 공유 지식 베이스는 지식 유형 `knowledge_type`과 `effective_knowledge_type`(같은 값)을 가진다. 개인 지식 베이스는 지식 유형이 없다: API의 두 필드가 `null`이다. 공유 지식 베이스의 미판정 단위는 지식 베이스의 지식 유형을 유효 세계관으로 가지고, 개인 지식 베이스의 미판정 단위는 미판정으로 남는다(`src/claire/collaboration/worldview.py::effective_unit_worldview`). 세계관이 `real`이고 활성 명제 하나 이상이 `fictional`인 엔티티는 **혼합**이다(API 필드 `mixed`; 저장하지 않고 보기마다 계산한다, `src/claire/collaboration/worldview.py::mixed_entity_ids`). 문서는 세계관이 없다. API는 문서마다 근거 행의 판정별 명제 수 `statement_counts`(`real`, `fictional`, `unjudged`)를 준다(`src/claire/collaboration/worldview.py::document_statement_counts`). 설계: [`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](../design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md) §4, §16.
- **단방향 방화벽 및 관리자 예외**: 공유 지식 베이스의 `real -> fictional` 전환, 포크, 기여, 큐레이션은 허용된다. 반대로 `fictional -> real` 전환은 시스템 방화벽(`src/claire/collaboration/worldview.py::check_shared_transfer`)이 차단한다(`403 worldview_firewall_blocked`). 개인 지식 베이스에서 `real` 공유 지식 베이스로 가는 문서는 투영(`src/claire/collaboration/worldview.py::project_extraction_for_real`)을 거친다: 허구 명제와 허구 관계는 빠지고(응답 `kept_statements`, `dropped_statements`), 미판정 단위가 있으면 `403 worldview_unjudged`, 남는 현실 명제가 없으면 `403 worldview_no_real_statement`로 거부된다. 공유 지식 베이스의 `fictional -> real` 예외 전환은 서버 관리자만 단계 인증과 사유(`reason`, 1–500자)를 갖추어 실행한다(`POST /api/admin/kb/{number}/worldview-override` 또는 관리자 `PATCH` `worldview_override=true`, `kb_worldview_overrides` 감사 기록). 바꾸면 그 지식 베이스는 호환되지 않는 테마에서 빠지고 다음 테마 판정이 새 지식 유형의 테마에 넣는다.
- **식별자**: 저장소 `knowledge_bases.knowledge_type`, `knowledge_bases.effective_knowledge_type`, `themes.knowledge_type`, `entities.worldview`, `relations.worldview`, `propositions.worldview`, `proposition_evidence.worldview`, `kb_worldview_overrides`; JSON 필드 `knowledge_type`, `effective_knowledge_type`, `worldview`, `mixed`, `observation_worldviews`, `relation_worldview`, `statement_counts`, `kept_statements`, `dropped_statements`; 카탈로그 키 `kb.knowledge_type.*` (`label`, `real`, `fictional`, `mixed`).
- **쓰지 않는 이름**: "성격", 단독 "유형"·"type"(엔티티 유형, 출처 유형과 겹친다), 값 `real`의 "현실 세계"·"실제", 값 `fictional`의 "창작"·"가상".

---

### 1.11. 주소 (Address): 고유 주소, 엔티티 주소, 주소 토큰, 링크 공개
- 설계: [`PERMALINK_UNIFICATION_DESIGN.md`](../design/PERMALINK_UNIFICATION_DESIGN.md). 현재 동작: [`PERMALINKS.md`](PERMALINKS.md).
- **고유 주소 (Permalink)**: 문서 또는 노트 하나의 주소 `{origin}/silvercord/{주소 토큰}`. 이용자가 열고, 복사하고, 공유하는 주소는 이것 하나다.
- **Silvercord (`/silvercord/`)**: 고유 주소의 경로 이름. **ActivityPub 객체가 될 수 있는 종류 전용이다**: 문서(`Article`), 노트(`Note`). ActivityPub 객체가 아닌 종류는 이 경로를 쓰지 않고 자기 경로를 가진다. 새 종류를 더할 때 이 기준으로 경로를 정한다.
- **엔티티 주소 (Entity Address)**: 엔티티 하나의 주소 `{origin}/entity/{주소 토큰}`. 열면 그 지식 베이스의 그래프에서 엔티티가 선택된다. 엔티티는 ActivityPub 객체가 아니므로 Silvercord가 아니다.
- **주소 토큰 (Address Token)**: 주소의 마지막 경로 조각. 무작위 16자이며, 항목마다 하나이고 바뀌지 않는다. 주소 대장(`permalinks` 테이블)이 준다.
- **2계층 식별자 분리 (`PR-D6`)**: `doc_id`·`ent_id`는 내부 저장소·REST API·MCP에서 쓰는 비밀이 아닌 식별자이며, 16자 주소 토큰(79비트)은 문서·노트·엔티티의 유일한 이용자용 주소 식별자다. 이용자 화면 주소와 표현 하위 경로(`/silvercord/{token}/raw`, `/silvercord/{token}/export/{format}`)에는 주소 토큰만 쓴다.
- **링크 공개 (Link Access)**: 주소를 가진 사람은 누구나 읽게 하는 항목의 설정. 주소는 그대로이고 접근만 바뀐다. 노트의 `public`·`unlisted` 가시성은 별도 규칙이며(`unlisted`는 `noindex, nofollow`), 비공개(`followers`, `direct`, `kb`) 노트는 Silvercord 주소를 가지지 않는다(`FNU7`).
- **게시물 (Post)**: 타임라인에 나오는 노트 또는 문서. **노트 (Note)**: 계정이 서버에서 쓰는 짧은 공개 게시물. 타임라인에서 문서의 종류 이름은 "문서"다. "아티클"은 프로토콜 타입 `Article`을 가리킬 때만 쓴다. **적재 본문**은 문서의 한 부분(Claire가 만든 본문)이며 문서의 다른 이름이 아니다.

### 1.12. 선호 언어 (Preferred Languages) 와 서버 기본 언어 (Server Default Language)
- **선호 언어**: 계정마다의 순서 있는 언어 목록(`accounts.preferred_languages`). 화면이 지원하는 첫 언어가 그 계정의 화면 언어이고, 그 계정의 작업은 이 목록으로 동영상 자막 순서, 음성 전사 힌트, 이미지 설명(VLM) 언어를 정한다. `en`은 항상 목록에 있다. 추출 출력 언어와 엔티티 언어는 정하지 않는다.
- **서버 기본 언어**: 관리자가 `/admin/server`에서 고르는 언어 목록(`server_settings.default_languages`). 자기 목록이 없는 계정과 계정이 없는 작업이 쓴다. 고르지 않을 수 있다.
- **쓰지 않는 이름**: "인터페이스 언어 설정"(계정 화면의 설정 이름으로), "프로젝트 광역 선호 언어". 로그인하지 않은 방문자의 화면 언어(`CLAIRE_LANG`)는 "방문자 화면 언어"라고 쓴다.

### 1.12a. 계정 시간대 (Time Zone of an Account)
- 설계: [`TIME_AND_LOG_UNIFICATION_DESIGN.md`](../design/TIME_AND_LOG_UNIFICATION_DESIGN.md) §3.7. **상태**: 구현됨(TL6, 스키마 v61).
- **계정 시간대**: 사람이 고른 시간대(`accounts.time_zone`, IANA 이름), 고르지 않았으면 그 계정의 브라우저가 마지막으로 알린 시간대(`accounts.time_zone_seen`), 둘 다 없으면 없음. 사람에게 보이는 시각(브라우저의 `ClaireTime`, 텔레그램, 내보내기)은 이 시간대를 쓴다. `/account/profile`의 카드 "시간대"에서 "자동"을 끄고 고른다.
- **쓰지 않는 이름**: "타임존", "표준 시간대"(화면 이름으로). 서버나 컨테이너의 시간대 설정은 없다(TD1).

### 1.13. 정리본 (Rendition)과 정리본 템플릿 (Rendition Template)
- 설계: [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md). **상태**: 정리본 템플릿의 문안만 구현되었다(`src/claire/extract/rendition_templates.py`, [EXTRACTION.md](EXTRACTION.md) §2.2). 나머지는 설계 확정이며 아직 구현되지 않았다. 아래 정의는 용어 계약이며 구현(E3 이후)은 이 이름을 쓴다.
- **정리본 (Rendition)**: 문서의 가독 본문(상세) 하나를 정리본 템플릿 하나로 만든 것. 문서 하나는 템플릿마다 정리본을 하나까지, 모두 세 개까지 가진다. 같은 템플릿의 정리본을 다른 이용자, 다른 모델, 다른 서버가 따로 만들 수 있다. 초록, 엔티티, 관계는 문서에 속하고 정리본에 속하지 않는다.
  - 쓰지 않는 이름: "에디션"(옛 설계 이름), "판", "버전", "리비전"(리비전은 시간에 따른 변경이고 정리본은 나란히 있는 본문이다).
- **정리본 템플릿 (Rendition Template)**: 본문 프롬프트의 고정 지시문. 코드가 정하며 계정은 만들 수 없다. 템플릿마다 식별자와 버전이 있다.

  | 식별자 | 이름 | 내용 |
  | :--- | :--- | :--- |
  | `standard` | **기본** | 지금의 본문 프롬프트에서 두 가지를 바꾼 것: 원문 표를 쓰지 않고 핵심 수치는 문장으로 쓴다, 수식은 대표 공식만 쓴다. 대표 정리본이 이 템플릿을 쓴다. |
  | `concise` | **간결** | A4 1장 안팎의 짧은 본문. 섹션 순서는 핵심, 내용, 결과와 수치, 한계이다. 결과와 수치 섹션에서만 핵심 수치를 간추려 표로 쓰고, 그 밖의 원문 표는 쓰지 않으며 수식은 대표 공식만 쓴다. |
  | `academic` | **학술** | 지금의 본문 프롬프트와 같은 문안(표와 수식 모두). |

  - 쓰지 않는 이름: 템플릿 이름으로 "상세"(본문 자체가 상세), "학문 특화"와 "수학 제외"(옛 이름), 단독 "프롬프트", "초점"(`focus`는 봉인된 데이터), 자리표시자 값 `default`(`prompt_template`).
- **템플릿의 구성**: 모든 템플릿은 공통 원칙(지금의 본문 프롬프트의 규칙 17개)을 받고, 자기 특성만 바꾼다. 공통 원칙 가운데 AsciiDoc만 쓰기, 문어체, 인용 규칙, 강조, 고유명사, 약어 표기, 원문에 없는 내용 금지, 절단 섹션 제외, 저자 줄 금지, 요약 작성 배제(문서에 초록이 따로 있다), 괄호 표기(설명 괄호는 앞말과 한 칸 띄어 쓴다)는 어느 템플릿도 바꾸거나 빼지 못하고 줄만 더할 수 있다. 여러 템플릿이 함께 쓰는 특성(원문 표 미사용, 대표 공식만)은 한 곳에 둔다.
- **대표 정리본 (Primary Rendition)**: 문서의 기본(`standard`) 정리본. 적재할 때마다 만들어지고 바뀌지 않는다. 그 ActivityPub 객체는 문서 객체다: 다른 서버에서는 제목, 초록, 고유 주소 링크로 된 게시물로 보이고, 본문은 Claire 서버에만 있다.
  - 쓰지 않는 이름: "기본 정리본"(기본은 템플릿 이름이다).
- **출처 식별자 (Source Identifier)**: 문서 출처의 정규화된 식별자. DOI, arXiv 주소, 정규 URL의 순서로 정한다. URL 없는 파일은 출처 식별자가 없다.
- **정리본 묶음 (Rendition Set)**: 같은 출처 식별자를 가진, 발행된 정리본 전체(이 서버와 다른 Claire 서버)와 읽는 이 자신의 정리본. 선택기는 묶음을 출처별(이 문서, 같은 출처 · 이 서버, 같은 출처 · 다른 서버)로 나누고, 그 안에서 기본, 간결, 학술 순서로, 같은 템플릿은 최신순으로 보인다.
- **+1 (Plus One)**: Claire 서버의 계정이 정리본 하나에 주는 표시: "같은 출처의 정리본 가운데 이 정리본을 추천한다". Claire 서버끼리만 주고받는다(활동 `claire:PlusOne`). 한 계정은 정리본 하나에 한 번 주고, 자기 정리본에는 주지 못하며, 언제든 거둘 수 있다. 점수에서 한 서버의 +1은 1,000개까지만 센다(지금 한 서버 단위가 받을 수 있는 계정 수의 추정). +1은 정렬에 쓰지 않는다.
  - 쓰지 않는 이름: 이 뜻으로 "좋아요", 별도 이름으로 "추천", "투표".
- **좋아요 (Like)**: 게시물에 대한 ActivityPub `Like`. 원격 게시물, 자기 노트, 발행한 문서(그 객체는 대표 정리본의 객체)에 준다. 페디버스의 모든 서버가 보낼 수 있다. +1과 다르다.
- **북마크 (Bookmark)**: 계정이 게시물이나 피드 항목에 붙이는 비공개 표시. 활동을 보내지 않고, 다른 계정과 다른 서버는 볼 수 없다. 북마크한 항목은 보존 기간이 지나도 남는다. 코드 식별자는 `starred`다.
  - 쓰지 않는 이름: 이 뜻으로 "별표". 지식 베이스 보기의 문서 "별표(고정)"는 다른 기록이다.
- **의견 (Opinion)**: 이 서버의 발행 객체에 달린 답글 글타래(답글의 답글 포함)에 있는, 모든 서버의 공개 게시물. 유효한 승인 증표가 있는 인용 게시물도 의견이다. 고유 주소 화면의 `의견` 탭이 보여 준다.
  - 쓰지 않는 이름: "댓글"(페이지의 기능 이름), "스레드"(글타래를 쓴다).
- **채우기 (Fill)**: 계정이 원격 액터를 팔로우한 뒤, 그 액터의 고정 글(`featured`)과 최근 글(`outbox` 첫 페이지)을 한 번 읽어 오는 것. 채운 글은 홈 흐름에 넣지 않고 그 액터의 보기에 "팔로우 전 글"로 보인다.
  - 쓰지 않는 이름: 화면에서 "백필".
- **출처 표기 (Citation)**: 문서나 정리본의 서지 참조. 기계가 읽는 `cite-as`와 citation 메타데이터이며, 화면의 복사 기능은 없다.
  - 쓰지 않는 이름: 이 뜻으로 "인용"(인용은 FEP-044f의 인용 게시물이다).

### 1.14. 발행 (Publication / Publish)
- 설계: [`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](../design/DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) §5.9. **상태**: 구현됨(단계 E0, 2026-11-26; 노트까지 통일 2026-12-13): 카탈로그 값과 키.
- **발행 (Publication / Publish)**: 게시물(노트 또는 문서, §1.11)을 공개 ActivityPub 객체로 내보내는 동작. 노트와 문서 모두에 같은 낱말을 쓴다.
  - **문서의 발행**: 공개 개인 지식 베이스의 문서를 공개 ActivityPub 객체(수신 범위 공개, 팔로워의 서버에도 전달)로 내보내고, 그 정리본을 Claire 서버에 내주는 동작. 흐름 "교류 · 적재 · 발행"의 3단계다. 코드 식별자는 `publish`다.
  - **노트의 발행**: 노트(답글과 인용 포함)를 보내는 동작. 한국어 화면은 "발행", 영어 화면은 "Publish"다. 카탈로그 키는 `home.note_dlg.publish*`이고, 글타래의 시각 표시는 노트와 문서가 같은 키 `home.thread.published`를 쓴다.
  - 쓰지 않는 이름: 노트나 문서를 보내는 동작에 "게시", 영어 동사 "post". 게시물(Post)은 타임라인 항목의 이름으로 남는다(§1.11).

### 1.15. 선언적 TBox (Declarative TBox)
- 설계: [`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](../design/DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md) §2. **상태**: 구현됨 (`src/claire/ontology/tbox.py::TBOX_VERSION` = `"tbox-v2"`; `tbox-v2`는 [`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](../design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md) §17의 클래스 `Place`·`CreativeWork`·`PhysicalObject`와 관계 `located_in`·`member_of`·`appears_in`을 더했다).
- **정의**: 평면 열거형(`EntityType`, `RelationType`)을 확장해 클래스 계층(`ClassDef`: `subClassOf`, `is_abstract`, `is_generic`, `disjoint_with`)과 관계 공리(`RelationDef`: `subPropertyOf`, 다중 `domain_types`·`range_types`, `inverse_of`, `symmetric`, `materialize_symmetry`, `transitive`, `acyclic`, `exclusive_temporal`, `disjoint_with`)를 선언하는 레지스트리(`TBoxRegistry`).

### 1.16. 명제 및 명제 근거 (Proposition & Proposition Evidence)
- 설계: [`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](../design/DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md) §4–§5. **상태**: 구현됨 (`SCHEMA_VERSION = 66`, [`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md) v66).
- **명제 (Proposition / `propositions`)**: 엔티티 관찰(`predicate = 'observation'`, `object_entity_id IS NULL`) 또는 유향 관계(`object_entity_id IS NOT NULL`)의 1급 사실 단위다. `origin`(`asserted`, `rule_inferred`, `cross_linked`), `rule_id`, 정규화 UTC 반열린 시간 유효 구간 `[valid_from, valid_to)`, `superseded_at`, `contradiction_group_id`를 갖는다.
- **명제 근거 (Proposition Evidence / `proposition_evidence`)**: 각 명제를 뒷받침하는 출처 문서(`document_id`), 추출(`extraction_id`), 인용문(`quote`), 원문 문자 위치(`span_start`, `span_end`)를 기록한다.

### 1.17. 결정론적 규칙 추론 및 모순 탐지 (Rule Inference & Contradiction Detection)
- 설계: [`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](../design/DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md) §3. **상태**: 구현됨 (`src/claire/ontology/inference.py`, `src/claire/store/inference.py`).
- **정의**: LLM 호출 없이(`PRINCIPLES.md` A2, `Invariant T2`) 단일 `kb_id` 경계 안에서(`Invariant T4`, 기반 세계관 상속은 보류) 실행하는 4종 결정론적 규칙이다: `RULE_SYMMETRY`(대칭 구체화), 유한 홉 `RULE_TRANSITIVE`(`RULE_TRANSITIVE_2HOP`, `RULE_TRANSITIVE_3HOP`, 0.85 감쇠), `RULE_ACYCLIC`(순환 차단/탐지, `cites` 제외), `RULE_CONTRADICTION`(비대칭 역관계·서로소 관계·도메인/치역 불일치·배타적 시간 중첩에 `contra_<16hex>` `contradiction_group_id` 부여).

### 1.18. 교차 레이어 브리지 및 테마 정본 레이어 (Cross-Layer Bridge & Theme Canonical Layer)
- 설계: [`CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md`](../design/CROSS_LAYER_WORLDVIEW_BRIDGE_AND_25D_VISUALIZATION_DESIGN.md). **상태**: 구현됨 (`SCHEMA_VERSION = 71`, [`SCHEMA_VERSIONING.md`](SCHEMA_VERSIONING.md) v71).
- **레이어 구독 (Layer Subscription / `kb_layer_subscriptions`)**: 한 지식 베이스가 활성 `Theme`을 참조 레이어로 구독하는 설정(선택 핀 `preferred_kb_id`, 한도 `max_layer_subscriptions_per_kb` 기본 12).
- **테마 정본 KB (Canonical Theme KB / `themes.canonical_kb_id`, `resolve_theme_canonical_kb`)**: 구독자의 `preferred_kb_id`, 테마의 `canonical_kb_id`, 활성 공유 KB의 `(visible_documents, total_entity_sources, -kb_id)` 순위로 결정되는 읽기 전용 참조 대상 KB (`src/claire/store/layer_bridges.py::resolve_theme_canonical_kb`).
- **교차 레이어 브리지 (Cross-Layer Bridge / `cross_layer_bridges`, `BridgeKind`)**: `relations`·`propositions`와 분리된 비오염 읽기 전용 포인터 (`about_work`, `discusses_fictional`, `based_on_real`, `same_subject_cross_layer`, `canon_variant_of`). 브리지의 출발 세계관은 출발 엔티티의 유효 세계관이고, 도착 세계관은 대상 테마 또는 공유 대상 KB의 지식 유형(개인 대상 KB는 대상 엔티티의 세계관)이다. 개인 KB의 미판정 엔티티에서 나가거나 들어오는 브리지는 사유와 해결 방법과 함께 거부된다(`422 bridge_source_unjudged`·`bridge_target_unjudged`, [`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](../design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md) §12, `src/claire/store/layer_bridges.py::require_source_entity_worldview`).
- **2.5D 고도 보기 (2.5D Elevation View / `elevationMode`)**: `z = 0` 기본 평면 위아래로 참조 레이어 평면(`z < 0` 허구, `z > 0` 현실)과 사선 브리지 빔을 투영하는 그래프 시각화 모드 (`src/bible/static/js/graph/engine.js`, `src/bible/static/js/graph/layout.js`).

## 2. 보안, 권한 및 인증 세션 용어 (Security & Auth)

HTTP API 및 시스템 접근 제어에 적용되는 역할과 자격 증명 용어이다.

| 용어 | 식별 코드 / 헤더 | 정의 및 권한 범위 |
|---|---|---|
| **소유자** | `owner` | 시스템의 모든 읽기·쓰기·재적재·관리자 설정을 수행할 수 있는 최상위 권한 등급. |
| **기여자 / 읽기 전용** | `read` | 지식 그래프 탐색, 문서 목록 및 상세 조회만 허용되고 일체의 변경 작업이 차단된 권한 등급. |
| **중재자 · 중재** | `moderator` (`kb.role.moderator`), `moderation` (`/moderation/*`) | 공유 지식 베이스의 구성원·설정·기여 심사와 중재 기록을 관리하는 역할(`moderator`)과 해당 활동(`moderation`). 이 역할과 활동은 항상 "중재자"·"중재"라고 쓴다. |
| **익명 접근** | `anonymous` | 인증되지 않은 상태. `knowledge_bases.is_public`과 문서 `hidden` 여부로 공개 읽기가 결정된다(구 `CLAIRE_ANONYMOUS_READONLY`는 v48에서 퇴역). |
| **스텔스 모드** | Stealth Mode (Fail-Closed) | 비인가자가 보호된 엔드포인트에 접근할 때 401/403 대신 404 Not Found를 반환하여 서비스의 실존 자체를 은폐하는 방어 규약. |
| **세션 토큰** | Session Token (`claire_session` / `__Host-claire_session`) | Same-Origin 쿠키 또는 `Authorization: Bearer <token>`으로 전달되는 서명된 HTTP 작업 세션 자격 증명(`X-Session` 헤더는 `RC5`에서 제거됨). |
| **부트스트랩 토큰 (퇴역)** | Bootstrap Token (Retired) | 구 초기 설정·텔레그램 일회용 링크 토큰(`claire auth`, `/?t=` 매직 링크)이며 `RC0`에서 퇴역·제거되었다. |
| **OAuth 2.1 권한 부여** | Built-in OAuth 2.1 AS (`oauth.py`, `oauth_cimd.py`) | 내장 OAuth 2.1 인가 서버가 PKCE(`S256`), CIMD, DCR, RFC 8707 `resource` 바인딩, Device Flow를 통해 발급하는 `sha256:` 저장 불투명 액세스·리프레시 토큰. 현재 구현 범위는 `API_AND_MCP_GUIDE.md` §2.5에 있다. |
| **IdP 항목** | IdP entry (`IdpProviderMeta`, `data/auth/idp_providers.json`) | 관리자가 Claire에 설정한 외부 표준 OpenID Connect(`type="oidc"`) 신원 공급자 하나. 항목 ID가 콜백 경로 `/auth/oidc/{id}/callback`에 들어간다. LLM 공급자(`PROVIDERS.md`)와 구별하려고 "공급자"라고만 쓰지 않는다. [ACCOUNTS.md](ACCOUNTS.md) §10. |
| **외부 신원** | External identity (`account_identities`) | 검증된 ID 토큰의 `(iss, sub)` 쌍. Claire는 IdP의 사람을 이 쌍으로만 식별하고, 이메일로 계정을 합치지 않는다. 외부 신원을 계정에 묶은 기록이 **연결**(link)이고, 계정을 만든 IdP 가입이 만든 연결이 **기원 연결**(`created_account = 1`)이다. |
| **신뢰 가입** | Trusted signup (`trusted_signup`) | IdP 항목 단위 설정. 그 IdP가 인증한 사람이 첫 로그인에서 초대 없이 계정을 만든다. 클레임 필터(`signup_claim`, `signup_claim_values`)로 대상을 좁힐 수 있다. 이렇게 만든 계정은 그 IdP로만 로그인한다(IdP가 관리하는 계정). |
| **IdP 상태 확인** | Status check at the IdP (`idp_status.py`, `idp_account_grants`) | IdP 가입으로 만든 계정의 사람을 IdP가 아직 받아들이는지 Claire가 15분마다 저장한 offline refresh token으로 IdP에 묻는 일. IdP가 grant를 거부하면(`invalid_grant`) 계정을 정지하고 active OAuth 토큰을 즉시 폐기하며(`XD3`), 그 사람이 IdP로 다시 로그인하면 계정이 돌아온다. grant가 없어 물을 수 없는 계정이 **확인 밖 계정**이다. [ACCOUNTS.md](ACCOUNTS.md) §10. |

---

## 3. 용어 대조 및 매핑 표 (Canonical Mapping Matrix)

코드 및 DB 레벨에서 혼선을 방지하기 위한 대조표이다.

| 개념 | 한국어 표준명 | 영문 표준명 | Python 코드 식별자 | SQLite / 저장소 식별자 |
|---|---|---|---|---|
| 미가공 원문 | **원문** | Raw Content | `Document.raw_text`, `raw_text` | `documents.raw_text`, `*.txt.zst` |
| 원본 부가속성 | **원문 메타데이터** | Raw Metadata (`rawmeta`) | 외부 원본 메타데이터 (비영속/미검증) | PDF/HTTP 헤더 미가공 메타 |
| 지식 단위 | **문서** | Document | `Document`, `doc_id` | `documents` 테이블 |
| 적재 이력 | **적재 메타데이터** | Document Metadata (`docmeta`) | `Document.meta`, `doc.meta` | `documents.meta` (JSON) |
| 핵심 압축 | **초록** | Summary | `ExtractionResult.summary` | `documents.summary` (plain text) |
| 가독 본문 | **상세 (가독 본문)** | Rendered Detail | `render_detail`, `doc.detail` | `documents.detail` (AsciiDoc, [DOCUMENT_FORMAT.md](DOCUMENT_FORMAT.md)) |
| 컴파일 본문 | **사전 컴파일 상세** | Compiled HTML | `detail_html` | `documents.detail_html` |
| 템플릿 하나로 만든 본문 | **정리본** | Rendition | `RenditionTemplate`, `rendition_template()` (`src/claire/extract/rendition_templates.py`) | 설계 확정, 미구현: `document_renditions`, `claire:renditions` (§1.13) |
| 본문 지시문 | **정리본 템플릿** | Rendition Template | `RENDITION_TEMPLATES`: `standard` 기본, `concise` 간결, `academic` 학술 | 설계: `claire:template`, `claire:templateVersion` |
| 문서의 기본 정리본 | **대표 정리본** | Primary Rendition | — (설계) | 설계: `documents.detail*`가 그 본문, 문서 객체가 그 ActivityPub 객체 |
| 정리본 추천 표시 | **+1** | Plus One | — (설계) | 설계: 활동 `claire:PlusOne`, `rendition_plus_ones`, `claire:plusOnes` |
| 상세 패널 | **상세 뷰** | Detail View | `document_detail_route` | `GET /document?id=...` |
| 기본 개요 | **홈 화면** | Home View | `renderHome()`, `enterHome()` | `body[data-center-view="home"]`, `#homewrap` (`documents`, `entities`, `home`, `presentation`, `matrix` 적재 콕핏) |
| 우측 문맥 | **문맥 패널** | Context Panel | `hasContext()`, `isContextOpen()`, `syncWorkspaceLayout()` | `aside#detailpane`, 선택이 있을 때만 열린다 (`body.ctx-closed`, `claireContextOpen`) |
| 좌측 목록 | **목록** | List Pane | `aside#docs[data-list]`, `syncListPane()`, `listMode()` | `entities` 뷰 = 엔티티 목록, 그 외 뷰 = 문서 목록(`#listswitch` 퇴역) |
| 엔티티 선택 목록 | **선택 목록** | Selection List | `addToSelection()`, `generateReportFromSelection()` | `#dock-pane-selection`, `#reportbtn` (백엔드 `/synthesize`는 `trail_steps`·`synthesis_context` 호환 유지) |
| 색상 모드 | **색상 모드** | Color Scheme | `applyColorScheme()`, `toggleColorScheme()`, `window.toggleClaireColorScheme`, `window.__CLAIRE_ON_COLOR_SCHEME_CHANGE` | `data-color-scheme="light\|dark"`, `localStorage['claireColorScheme']` (구 `claireTheme`에서 1회 자동 이관), `#color-scheme-btn` |
| UI 스타일 | **UI 스타일** | UI Style | `console_ui_style.js::applyUiStyle`, `UIStyleMiddleware` | `data-ui-style="<slug>"`, `/admin/server`·`/account/profile`에서 선택 ([`UI_STYLES.md`](UI_STYLES.md)). 도메인 `theme`(지식 베이스 묶음) 및 `colorScheme`(`light`/`dark`)과 구분한다 |
| 엔티티 관찰 | **관찰/주장** | Observations | `observations` | 그래프 뷰 엔티티 목록의 펼친 행에 보인다 |
| 지식 실체 | **엔티티** | Entity | `Entity`, `ExtractedEntity` | `entities` 테이블 |
| 그래프 정점 | **노드** | Node | `node`, `nodes` (dict) | GraphView cytoscape element |
| 의미 연결 | **관계** | Relation | `Relation`, `ExtractedRelation` | `relations` 테이블 |
| 그래프 간선 | **링크 / 엣지** | Link / Edge | `edge`, `edges` (dict) | GraphView edge element |
| 도메인 격리 | **지식 베이스** | Knowledge Base | `KnowledgeBaseInfo`, `KnowledgeBaseManager`, `kb_id` | `knowledge_bases` 테이블, `*.kb_id`. v27 전 이름은 "테마"이며 이 뜻으로 "테마"를 쓰지 않는다 |
| 계정의 지식 베이스 | **개인 지식 베이스** | Personal Knowledge Base | `is_personal` | `knowledge_bases.is_personal = 1`. 지식 유형이 없다: `knowledge_type`과 `effective_knowledge_type`이 NULL이다. 단위마다 세계관이 있다 (§1.10) |
| 공동의 지식 베이스 | **공유 지식 베이스** | Shared Knowledge Base | `is_personal` | `knowledge_bases.is_personal = 0`. 소유자가 없고 항상 공개이며 지식 유형(`knowledge_type`·`effective_knowledge_type`)이 있다 |
| 지식 베이스의 묶음 | **테마** | Theme | `store/themes.py`, `collaboration/theme_judgement.py` | `themes`, `theme_knowledge_bases`, `theme_remote_knowledge_bases`. 같은 주제의 지식 베이스의 묶음. 테마마다 지식 유형이 하나 있다 (§1.9) |
| 현실·허구 구분 | **지식 유형** | Knowledge Type | `knowledge_type`, `effective_knowledge_type`, 카탈로그 `kb.knowledge_type.*` | `knowledge_bases.knowledge_type`, `knowledge_bases.effective_knowledge_type`, `themes.knowledge_type`. "성격", 단독 "유형"·"type"은 쓰지 않는다 (§1.10) |
| 지식 유형 값 `real` | **현실** | Real world | `real` | "현실 세계", "실제"는 쓰지 않는다 |
| 지식 유형 값 `fictional` | **허구** | Fiction | `fictional` | "창작", "가상"은 쓰지 않는다 |
| 판정되지 않은 단위의 세계관 | **미판정** | Not Judged | `worldview = NULL`, `statement_counts.unjudged` | 세계관이 없는 엔티티, 관찰, 관계, 명제. 공유 지식 베이스에서는 지식 베이스의 지식 유형을 유효 세계관으로 가진다 (§1.10) |
| 허구 명제를 가진 현실 엔티티 | **혼합** | Mixed | `mixed`, `mixed_entity_ids` | 세계관이 `real`이고 활성 명제 하나 이상이 `fictional`인 엔티티. 저장 값이 아니고 보기마다 계산하는 API 필드다 (§1.10) |
| 운영 단위 | **서버** | Server | `ServerMode`, `server_mode()`, `claire server check`, 서버 액터 `/ap/actors/server` | `server_settings` 테이블 (v25 전 이름 `instance_settings`). Claire 설치 하나를 Mastodon 문서([Mastodon 101](https://github.com/mastodon/blog/blob/master/content/posts/2018-08-21_Mastodon-101/index.md))처럼 "서버"라고 부른다. "인스턴스"는 쓰지 않는다 |
| ActivityPub 연합망 | **페디버스** | Fediverse | `nav.palette.group_fediverse`, `claire.fediverse_id` | ActivityPub 등으로 연결된 서버들의 네트워크 |
| 파일 투영 | **볼트 (폐기됨)** | Vault (Retired) | `vault_path` (legacy default "") | 제거됨 (영구 폐기) |
| 추출 지향성 | **초점** | Extraction Focus | `focus` | `documents.meta["focus"]` (데이터만 남음. 수집 초점은 봉인됨, CT28) |
| 국소 그래프 | **로컬 그래프** | Local Graph | `renderLocalGraphHtml()`, `ctx-local-graph` | 문서 문맥 패널 연결 탭의 인라인 SVG 그래프 (링 1 문서 엔티티 최대 24, 링 2 타 문서 연결 엔티티 최대 12) |
| 본문 마크 | **엔티티 마크** | Entity Mark | `applyEntityMarks()`, `claire-entity` | CSS Custom Highlight API 기반 리더 본문 엔티티 하이라이트 (DOM 트리 변경 없음) |
| 통합 검색·실행 창 | **명령 팔레트** | Command Palette | `ClaireCommandPalette` (`src/bible/static/js/command_palette.js`) | `<dialog id="cmdpalette">` 기반 명령·문서·엔티티 통합 검색 및 이동 모달 (`Ctrl+K`) |
| 링크 따라가기 | **링크 확장** | Link Expansion | `expand` (`src/claire/expand/`, `expand_queue`, `expand-loop`, `expand-run`, 등급 기능 `expand`, `CLAIRE_EXPAND_MAX`) | 적재한 문서의 링크를 따라가 관련 문서를 더한다. 깊이는 1로 고정이며 이름에 넣지 않는다. "1홉 확장"은 옛 이름이다 ([EXPANSION.md](EXPANSION.md)) |
| 자동 방식 | **자동 확장** | Automatic Expansion | `auto_expand`, `expand/automatic.py`, 원천값 `expand:<부모 id>` | LLM이 링크를 선별하고 확장 게이트를 통과한 링크를 독립 문서로 적재한다. 끄면 확장 제안이 남는다 |
| 버튼 제안 방식 | **확장 제안** | Expansion Proposal | `expand/proposal.py`, 원천값 `expand-proposal` | 자동 확장이 꺼져 있을 때 텔레그램 버튼으로 후보 링크를 제안한다 |
| 적재 관문 | **확장 게이트** | Expansion Gate | `expand/gate.py`, `judge_gate` | 관련성(0.7)·품질(0.6) 임계. 자동 확장과 맥락 조사가 함께 쓴다 |
| 대상 조사 | **맥락 조사** | Contextual Research | `src/claire/retrieval/research.py::contextual_research` | 사용자가 고른 대상을 맥락 안의 의미로 웹 조사한다. 링크 확장이 아니다. `fictional` KB에서는 `judge_gate`의 `worldview_aligned=True`와 명시적 `allow_fictional_web_ingest=True`가 모두 없으면 적재를 보류한다(`held_fictional_web_grounding`) |
| watch 문서 | **주기 재확인** | Watch | `watch_enabled`, `watch_interval_days`, `refresh_queue` (reason `watch`) | 등록 문서를 주기마다 다시 가져온다. "주기 크롤링", "주기 갱신"은 옛 이름이다 |
| 유사 문서 정리 (폐기됨) | **근사 중복 병합 (폐기됨)** | Near-Duplicate Merge (Retired) | `dedup-scan`, `dedup-merge`, `/dedup/*` | 제거됨 (영구 폐기). **문서 병합**(`document_merge`, `doc-merge`)으로 대체 ([`DOCUMENT_MERGE_AND_SPLIT_DESIGN.md`](../design/DOCUMENT_MERGE_AND_SPLIT_DESIGN.md) §12.1) |
| 같은 주제 자식 문서 | **동일 주제 출처 병합** | Same-Subject Source Merge | `same_subject`, `same_subject_merge`, `same_subject_shadow` | 링크 확장의 자식 문서를 새 문서로 만들지 않고 부모 문서의 추가 출처로 붙인다. 지금은 꺼져 있고, 모드 `shadow`는 판정만 기록한다 ([EXPANSION.md](EXPANSION.md) §3) |
| 해소 판정 감사 | **판단 기록 스트림** | Decision Stream | `ResolutionDecision` | `documents.meta.resolution_log` ([GRAPH_BUNDLE_REVIEW.md](GRAPH_BUNDLE_REVIEW.md)). 사용자 홈·작업 영역 UI는 퇴역했고 백엔드와 히트맵 매트릭스는 유지된다 |
| 기능 추가 단위 | **서버 플러그인** | Server Plugin | `plugin_host`, `claire.plugin_sdk`, `claire plugin` | `plugin.toml`이 있는 폴더 하나. 코어 파일을 고치지 않고 서버 기능을 더한다. 서버 관리자가 플러그인 폴더에 설치한다. "이용자 플러그인"은 쓰지 않으며 `agent_plugins/`의 **에이전트 플러그인**과 구분한다 ([INGESTION.md](INGESTION.md) §2.2) |
| 서버 관리자의 설치 위치 | **플러그인 폴더** | Plugin Folder | `CLAIRE_PLUGINS_DIR`, `plugin_folder()` | 호스트 `CB_PLUGINS_DIR`(기본 `./var/plugins`), 컨테이너 `/app/var/plugins`(읽기 전용). 데이터 폴더 밖이다 |
| 릴리스에 포함된 플러그인 | **프로젝트 플러그인** | Project Plugin | `ORIGIN_PROJECT`, 발행자 `claire` | 프로젝트 플러그인 폴더 `<app root>/plugins`와 `plugins/project.lock`에 있다. 출처 값 `project`(플러그인 폴더의 것은 `plugin_folder`) |
| 출처 하나의 플러그인 유형 | **적재 어댑터** | Ingest Adapter | 플러그인 유형 `ingest_adapter` | 레지스트리 항목(fetcher, 웹 어댑터)을 준다. "웹 어댑터"는 레지스트리 항목의 한 종류이고, 적재 어댑터 안에 들어갈 수 있다 |
| 처리할 요청을 알리는 기록 | **알림** | Notification | `notifications`, `claire.notifications`, `/api/me/notifications` | 계정 하나에게 연계 요청 하나(또는 한 묶음)를 알리는 `client.db`의 기록. 종류와 매개변수만 저장하고 문구는 카탈로그 `notify.<kind>.*`에서 만든다. 텔레그램 메시지(`src/claire/ops/notify.py`의 "push")나 외부 Mastodon 계정의 알림과 다르다 ([NOTIFICATIONS.md](NOTIFICATIONS.md)) |
| 다른 주체가 건 요청과 그 응답 | **연계 요청** | Linkage Request | 알림 종류 `KINDS` (분류 `request`·`answer`·`notice`) | 이 서버의 계정(플랫폼), 에이전트 플러그인(에이전트), 다른 서버의 액터(ActivityPub)가 만들어 계정의 결정을 기다리는 항목, 또는 계정이 건 요청에 온 응답. `/settings/connections`의 "연결", 공유 지식 베이스의 "상호 협력"과 다르다 |
| 알림을 받는 브라우저 | **웹 푸시 구독** | Web Push Subscription | `push_subscriptions`, `/api/me/push/subscriptions` | 계정의 브라우저 하나가 브라우저 제조사의 푸시 서비스로 알림을 받는 등록(RFC 8030). 화면에서는 "기기"라고 쓴다. 등록한 로그인 세션이 끝나면 지운다 |
| 알림이 여는 화면 | **진입 주소** | Entry Address | `notifications.target_path` | 계정이 그 항목을 보거나 결정하는 화면의 이 서버 경로(탭 포함). 예: `/moderation/kb/{번호}?tab=queue` |
| 정적 에이전트 번들 | **에이전트 플러그인** | Agent Plugin | `agent_plugins/`, `fofwisdom/claire-agents` (버전 정본: `agent_plugins/marketplace.toml`), `plugins/antigravity/claire`, `plugins/claude/claire`, `plugins/codex/claire` | 전역 MCP 서버(`"claire"`)와 분리해 각 `client.toml` `[adapter]` 선언으로 통합 `claire` + 3종 하위 명령(`claire ingest`·`claire regenerate`·`claire query` / `$claire ...` / `/claire:ingest`·`/claire:regenerate`·`/claire:query`)·격리 추출 서브에이전트·규칙/가드(`hooks/hooks.json`, 숨겨진 `extract-runner` 포크 러너, Codex `agents/claire-extractor.toml` `sandbox_mode = "read-only"`, Antigravity 최대 3개 `suggestedPrompts`)를 담아 전용 마켓플레이스 저장소로 배포하는 정적 에이전트 번들. 서버 런타임(`plugin_host` **서버 플러그인**)에 적재하지 않으며 Python 실행 진입점·비밀키·실행 비트를 금지한다. 옛 이름: 에이전트 클라이언트(Agent Client) — 쓰지 않는다 ([EXTRACTION.md](EXTRACTION.md) §9, [API_AND_MCP_GUIDE.md](API_AND_MCP_GUIDE.md) §3.4, [AGENT_CLIENT_COMMON_SPEC.md](../design/AGENT_CLIENT_COMMON_SPEC.md)) |
| 추출 실행 주체 선택 | **추출 모드** | Extraction Mode | 적재 요청의 `extraction_mode` (`provider` \| `client`), `raw_inbox.extraction_mode` | 적재 요청마다 고르는 추출 경로(계정 설정 아님, AED4-rev). `provider`는 서버 API로 즉시 추출하고(화면: "API로 바로 적재"), `client`는 원문을 `pending` 상태로 스테이징해 연결된 `agent_plugin`가 MCP/HTTP로 추출·제출한다(화면: "에이전트 플러그인 대기"). API가 있는 계정의 기본값은 `provider`, 없으면 `client`뿐이다. 에이전트 플러그인의 요청은 서버 API를 쓰지 않는다 ([INGESTION.md](INGESTION.md) §1, [EXTRACTION.md](EXTRACTION.md) §9) |
| 클라이언트 추출 대기 원문 | **스테이징 출처** | Staged Source | `documents.extraction_status = 'pending'`, `raw_inbox.status = 'staged'`, `claim_token` | 추출 모드 `client`로 `full_content=True`로 저장된 미추출 문서. 추출 완료(`extracted`) 전까지 질의·원문·공유·리서치·연합에서 격리되며 `recover-loop`도 건너뛴다 ([EXTRACTION.md](EXTRACTION.md) §9) |
| 에이전트에게 묻는 서버 판정 | **판단 요청** | Judgement Request | `judgement_requests`, `payload.judgements`, `client_judgement_requests`, id `m_`·`r_`·`w_` | 에이전트 플러그인 경로의 dry run이 돌려주는 질문(동일 엔티티, 교차 연결, 주기 재확인). API 경로가 서버 모델에 묻는 질문과 같은 지점·같은 프롬프트다. 에이전트는 커밋 페이로드의 `judgements`로 답하고, 답하지 않은 요청은 안전한 기본값(병합·연결 없음, 주기 재확인 필드 변경 없음)과 기록 `agent_unanswered`를 받는다. **판단 기록 스트림**(Decision Stream)과 다른 개념이다 ([EXTRACTION.md](EXTRACTION.md)) |
| 플러그인 버전 | **플러그인 리비전 · 추종 커밋** | Plugin Revision · Core Commit | `revision`, `core_commit` | 버전은 이 두 값이다(`r3 @ 6010d69b`). 리비전은 커밋된 변경마다 1씩 오른다. 추종 커밋은 작성자가 기준으로 삼은 코어 커밋의 40자 해시다. "기여 리비전"(`kb_contribution_revisions`)과 다르다. API 수준(`api`)은 버전이 아니라 호환성 필드다 |
| 배타 선택 | **겹침** | Overlap | `overlap_group`, 상태 `overlap`, 오류 `plugin_overlap` | 같은 유형의 두 플러그인이 같은 종류·이름의 항목이나 같은 호스트를 가지면 겹친다(`*`는 제외). 겹침 그룹에서 하나만 켤 수 있다 |
| 판정 권한 없는 평가 | **Jev shadow 평가** | Jev Shadow Evaluation | `shadow.role = "shadow"` | 같은 후보를 Jev에 동시 질의하고 결과만 판정 기록에 남긴다 ([GRAPH_BUNDLE_REVIEW.md](GRAPH_BUNDLE_REVIEW.md) §5) |
| Jev shadow 쌍을 사람이 판정 | **엔티티 쌍 검토** | Entity Pair Review | `pair_review_items`, `pair_review_verdicts`, `/api/me/pair-review` | 정보가 있는 shadow 쌍과 별칭 교정의 중복 판정(사유 `alias_collision`)을 대기열에 넣고, 그 지식 베이스를 읽을 수 있는 계정이 판정한다. 판정 2개 이상, 2/3 이상 일치가 합의 라벨이다. 중복 판정 항목은 Jev 수치에 넣지 않는다 ([GRAPH_BUNDLE_REVIEW.md](GRAPH_BUNDLE_REVIEW.md) §5.5) |
| 제3 엔진의 미리 낸 답 | **사전 라벨** | Pre-label | `prelabel_*`, `decisions_prelabel` | Gemini Decisions API의 확률. 라벨로 세지 않고 사람 판정과 비교만 한다. 10건 중 3건은 판정 전까지 숨긴다 |
| 동일 엔티티 기준 | **동일 엔티티 규칙** | Same-Entity Rule | `same_entity_rule.py`, `SAME_ENTITY_RULE_VERSION` | LLM 판정, Jev, 사전 라벨, 사람 판정이 함께 쓰는 한 기준. 버전·에디션·제품과 회사·넓은 개념과 좁은 개념은 다른 것이다 |
| 그래프를 바꾸는 정비 작업의 콘솔 | **그래프 정비** | Graph Maintenance | `graph_maintenance.py`, `console_graph.js`, 역량 `maintain` | `/admin/graph`, `/api/admin/graph/*`. 서버 관리자가 끊긴 참조 정리, 별칭 교정, 엔티티 쌍 검토 현황, 문서 병합을 한곳에서 보고 실행한다. 실험실(`/laboratory`)은 측정만 하고 그래프를 바꾸지 않는다 ([ACCOUNTS.md](ACCOUNTS.md)) |
| `heal_graph` | **끊긴 참조 정리** | Broken Reference Cleanup | `heal_graph` (코드 이름 유지, `dry_run`), `claire doctor --heal`, `claire audit --check graph --heal` | 없는 엔티티를 가리키는 관계, 없는 문서를 가리키는 출처, 출처 없는 엔티티, 엔티티 없는 임베딩을 지우고 엔티티 검색 색인을 다시 만든다. 내용을 판단하지 않는다. "지식그래프 수복"은 옛 이름이다 |
| 이 기능 | **별칭 교정** | Alias Correction | `claire.extract.alias_correction*`, `claire alias-correction` | 다른 것을 가리킬 수 있는 별칭을 찾아 Gemini Decisions에 묻고, 별칭을 제거·이전하거나 두 엔티티를 중복으로 판정한다. "셀프 힐링"은 요청의 말이고 화면 용어가 아니다 ([EXTRACTION.md](EXTRACTION.md) §4.7) |
| 엔티티 하나의 의심 별칭 하나 | **교정 건** | Correction Case | `alias_correction_cases` | (지식 베이스, 엔티티, 별칭) 하나와 그 스냅숏·근거·답·상태. 분류는 `name_collision`, `shared_alias`, `version_alias` |
| 별칭이 엔티티를 가리키지 않는다는 기록 | **별칭 제외** | Alias Exclusion | `alias_exclusions`, 동작 `exclude_alias` | 해소는 이 별칭으로 그 엔티티에 일치시키지 않고 그 별칭을 다시 더하지 않는다. "금지"·"차단"은 쓰지 않는다(도메인 차단 목록이 "차단"을 쓴다) |
| 적재 때 다른 엔티티 이름인 별칭을 거르는 규칙 | **진입 검사** | Admission Check | `collision_other`, `rollback_payload.refused_aliases` | 병합과 신규 생성이 같은 지식 베이스의 다른 엔티티 이름인 별칭을 더하지 않고, Gate 1b가 그 별칭으로 다른 후보를 일치시키지 않는다(그 이름의 엔티티와는 일치한다). 거른 별칭은 적재 뒤 `alias_present = 0`인 교정 건이 된다. 모델을 부르지 않는다 |
| 별칭을 지우는 동작 | **별칭 제거** | Alias Removal | 동작 `remove_alias`, 제안 `remove` | 엔티티에서 별칭을 지우고 별칭 제외를 만든다 |
| 별칭을 옮기는 동작 | **별칭 이전** | Alias Move | 동작 `move_alias`, 제안 `move` | 별칭을 다른 엔티티로 옮기고 원래 엔티티에 별칭 제외를 만든다 |
| 진입 검사가 거른 별칭을 더하는 동작 | **별칭 인정** | Alias Admission | 동작 `admit_alias`, 제안 `admit` | 판정 `apply`만 더한다(역할 `propose`만, 자동 교정 없음). 되돌리면 지운다 |
| 두 엔티티가 한 대상이라는 판정 | **중복 판정** | Duplicate Judgement | 제안 `duplicate` | 엔티티 쌍 검토 항목(사유 `alias_collision`)이 된다. 병합하지 않는다 |
| 교정 건·병합 제안에 대한 사람의 결정 | **판정** | Verdict | `alias_correction_verdicts`, `document_merge_verdicts` | `apply`, `reject`, `unsure`, 그리고 자동 교정의 `confirm`. 엔티티 쌍 검토·별칭 교정·문서 병합에서 같은 말로 쓴다 |
| 사람 없이 적용하는 역할 | **자동 교정** | Automatic Correction | 역할 `auto`, 행위자 `engine:auto`, 알림 `alias_correction_auto` | 동작 분류(`remove`, `move`)가 이 역할이고 연속 확인 건수가 유지되는 동안 일괄 점검이 바로 적용한다 |
| 사람을 기다리는 역할 | **제안** | Proposal | 역할 `propose` | 교정 건이 판정을 기다린다. 초기값이다 |
| 자동 교정에 필요한 연속 정답 라벨 수 | **연속 확인 건수** | Required Streak | 설정 `alias_correction.required_streak.<분류>` | 그 동작 분류의 최근 N개 라벨(현재 모델)이 모두 정답이어야 한다. 초기값 10, `/admin/graph`에서 1~1,000 |
| 오픈 교정 건을 묻는 실행 | **일괄 점검** | Sweep | `run_sweep`, `alias_correction_sweeps`, `claire alias-correction sweep` | 서버 배치. 콘솔 단추, CLI, 켜져 있을 때 refresh 루프가 시작한다. 적재 중에는 돌지 않는다 |
| 클래스·관계 계층과 공리 선언 | **선언적 TBox** | Declarative TBox | `TBoxRegistry`, `ClassDef`, `RelationDef`, `TBOX_VERSION` (`src/claire/ontology/tbox.py`) | flat 열거형을 확장한 19개 클래스 격자와 14개 관계 공리 (§1.15) |
| 1급 관찰·관계 진술 단위 | **명제** | Proposition | `upsert_proposition`, `PropositionItem` | `propositions` 테이블 (`origin`, `rule_id`, `valid_from`, `valid_to`, `superseded_at`, `contradiction_group_id`) (§1.16) |
| 명제의 문서·위치 근거 | **명제 근거** | Proposition Evidence | `add_proposition_evidence`, `PropositionEvidenceItem` | `proposition_evidence` 테이블 (`document_id`, `extraction_id`, `quote`, `span_start`, `span_end`) (§1.16) |
| UTC 반열린 시간 유효 범위 | **시간 유효 구간** | Temporal Validity Interval | `normalize_utc_instant`, `validate_temporal_interval`, `instant_in_interval` (`src/claire/store/temporal.py`) | `[valid_from, valid_to)` 반열린 UTC ISO-8601 구간 (`YYYY-MM-DDTHH:MM:SSZ`) |
| LLM 없는 결정론적 간선 생성·검증 | **규칙 추론** | Rule Inference | `reconcile_kb`, `materialize_symmetry_for_edge` (`src/claire/store/inference.py`) | `RULE_SYMMETRY`, `RULE_TRANSITIVE_2HOP`/`3HOP`, `RULE_ACYCLIC`, `RULE_CONTRADICTION` (§1.17) |
| 공존 불가능한 활성 명제 묶음 | **모순 그룹** | Contradiction Group | `ContradictionRecord`, `deterministic_contradiction_group_id` (`src/claire/ontology/inference.py`) | `propositions.contradiction_group_id` (`contra_<16hex>`), `/admin/graph` 표시 |
| 같은 KB 문서의 비파괴 통합 기능 | **문서 병합** | Document Merge | `document_merge`, `doc-merge` | 기록된 단언(`document_merges`, `document_merge_members`)으로 한 지식 베이스의 둘 이상 문서를 하나의 단위로 보인다. 구성 문서의 저장 데이터를 바꾸지 않는다. 엔티티 병합·테마 병합·기여 병합과 다르다 |
| 중복 적재 병합 종류 | **복본 병합** | Duplicate Merge | kind `duplicate` | 내용이 같은 문서들의 병합. 결정론적 규칙으로 고른 대표 문서 하나만 목록에 보인다 |
| 복본 병합에서 보이는 문서 | **대표 문서** | Representative | `representative_document_id`, role `representative` | 적용 시점의 결정론적 보존 규칙(비숨김 우선, 비부분 우선, 최장 원문, 최조 적재 시각, ID 사전순)으로 선택된 문서 |
| 복본 병합의 나머지 구성 문서 | **복본** | Copy | role `copy` | 복본 병합에서 대표 문서가 아닌 구성 문서. 고유 주소로 계속 읽을 수 있으며 목록에서는 대표 문서로 접힌다 |
| 분할 문서 병합 종류 | **합본 병합** | Compilation Merge | kind `compilation` | 한 저작물의 순서 있는 부분 문서들을 묶는 병합. 새 합본 문서를 만들어 목록에 보인다(v1에서는 그래프 추출 없음) |
| 합본 병합이 만든 새 문서 | **합본** | Compiled Document | `compiled_document_id`, `source_type='compilation'`, role `compiled` | 부분 문서들의 원문을 순서대로 이어 만든 캐시 문서. 분리하면 은퇴(`retired`)한다 |
| 합본 병합의 구성 문서 | **부분 문서** | Part | role `part` | 합본 병합에 속한 개별 순서 문서. 고유 주소로 계속 읽을 수 있으며 목록에서는 합본으로 접힌다 |
| 병합 되돌리기 동작 | **문서 분리** | Document Split | action `split`, `split_reason` | 열린 병합을 닫고 합본을 은퇴시키며 구성 문서를 다시 별도 문서로 보인다 |
| LLM이 만든 병합·분리 제안 | **병합 제안** | Merge Proposal | `document_merge_proposals` | LLM 판정과 인용 검증을 통과한 제안(`duplicate`, `compilation`, `split`). 사람 세션 판정을 기다린다 |
| 결정론적 신호로 모은 후보 | **병합 후보** | Merge Candidate | `document_merge_candidates` | 적재·갱신·탐지 때 결정론적 신호로 등록한 후보 집합. 모델 호출 전 불변식 검사를 거친다 |
| 동일 집합 재제안 방지 기록 | **병합 제외** | Merge Exclusion | `document_merge_exclusions` | `reject` 판정 또는 `person`/`proposal` 분리가 남기는 제외 기록. 구성 문서 내용 해시가 바뀌기 전까지 같은 집합을 다시 제안하지 않는다 |
| 열린 후보를 LLM에 묻는 실행 | **병합 점검** | Merge Sweep | `doc-merge sweep`, `document_merge_runs` | 지식 베이스의 열린 병합 후보를 검사해 제안을 만드는 배치 실행. 적재 중에는 돌지 않는다 |
| 공유 KB 다중 에이전트 ActivityPub 협업 | **서기 연맹** | Scribe Federation | `scribe_federation_state`, `scribe_timeline_entries`, `agent_identities`, `@scriptorium` | 공유 지식베이스의 사건(Case) 단위 다중 LLM 에이전트 ActivityPub 타임라인 협업 기능. 생성 시 옵트인하며 관리자·중재자가 영구 종료하면 재시작할 수 없다 ([`FEDERATION.md`](FEDERATION.md) §45) |
