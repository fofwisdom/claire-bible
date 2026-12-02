# Publish View and Publication Preview of `/syndication` (`PUBLISH_VIEW_AND_PREVIEW_DESIGN`)

Rev. 4, 2026-12-02. Status: implemented (PV1 to PV7) on main; the current state is in [`FEDERATION.md`](../implementation/FEDERATION.md) Sections 4.4, 7.5, 7.6, 7.7, and 19. Prototype: [`prototypes/publish_preview_prototype.html`](prototypes/publish_preview_prototype.html).

## 1. Owner request (2026-12-02)

- "발행 단추를 눌렀을 때 팝업 화면이 보이는데, 이 단계에서 발행을 누르면 실제로 어떤 형태로 발행되는 지 이용자가 전혀 알 수 없습니다. ActivityPub으로 발행했을 때 어떻게 구현되는 지에 대해 미리 주기 위해 프로토타입 만들어 살핀 후 구현하고 싶습니다."
- After the first prototype (a dialog with previews): "팝업은 UX에 나빠보입니다. 팝업 없이 신디케이션의 문서 목록 뷰영역을 발행 뷰로 바꿔 보여줄 수 있도록 하여 표시해주세요."
- After Rev. 1: "발행 시의 첫 줄 내용을 문서 제목에서 정리본 제목으로 변경합니다. 구현하세요."

## 2. Facts at the base commit (`b93acce3`)

1. The publish dialog `#modal-publish` (`src/bible/templates/syndication.html`, `openPublishModal` in `src/bible/static/js/syndication_live.js`) shows the document, the handle, the rendition chips, and one notice paragraph. It shows no preview ([`FEDERATION.md`](../implementation/FEDERATION.md) Section 7.7).
2. The delivered object is an `Article` (`sidecar/fedify/src/sidecar.ts` `#article`): `name` (title), `content` (`_published_object_content` in `src/claire/api/federation_routes.py`: the summary cut at 500 characters as one paragraph, then a paragraph with the permalink), `url` (the permalink `/silvercord/{token}`), `published`, `updated`, `to` Public, `cc` followers. It has no `summary`. The body is never in the object.
3. Mastodon (source on `main`, read 2026-12-02): `Article` is in `CONVERTED_TYPES` (`app/lib/activitypub/activity.rb`). For a converted type, `processed_text` (`app/lib/activitypub/parser/status_parser.rb`) is `<h2>name</h2>`, then `summary` if present, then the linkified `url`; `content` is not used, and `summary` is not a content warning (`processed_spoiler_text` is empty). The sanitizer changes `h1`–`h6` to `<p><strong>` (`lib/sanitize_ext/sanitize_config.rb`). Thus with the object of fact 2, a Mastodon user sees the title and the link only; the summary shows only in the link card.
4. The link card comes from the Open Graph tags of the permalink page (`render_open_graph_tags` in `src/bible/web/metadata.py`): title 100 characters, description 220 characters, the preview image or the site icon.
5. The Claire client treats each `summary` as a content warning: `_item_view` in `src/claire/api/accounts_routes/federation.py` (`warned = item.sensitive or bool(item.summary)`, the list text is empty) and `renderList` / `entryHtml` in `src/bible/static/js/syndication_client.js`. The item JSON already has `type` (`object_type`).
6. `GET /api/federation/status` gives `followers.total` only (FEDERATION.md Section 7.5, `account_federation_status`).
7. Publication makes the permalink public: the body of the document is readable at `/silvercord/{token}` without sign-in. The old notice "적재 본문은 전달하지 않습니다" is true but can be read as "the body stays private".
8. Software other than Mastodon (for example Misskey forks) was not examined.

## 3. Owner decisions (2026-12-02)

| ID | Question (from the agent) | Answer |
| :--- | :--- | :--- |
| PV0 | — (owner request) | No dialog. The document list area of `/syndication` changes into the publish view. |
| PV-Q1 | Add `summary` to the `Article` so that Mastodon shows the abstract? | Yes. |
| PV-Q2 | Preview layout: A (tabs) or B (three previews side by side)? | A, tabs. |
| PV-Q3 | Show the recipients ("팔로워 12명 · 서버 7곳")? | Yes. |
| PV-Q4 | Split the notice into three lines (who sees it, what goes, removal) and state that the permalink shows the body? | Yes. |
| PV5 | — (owner request, after Rev. 1) | The first line of a publication (`name`) is the title of the rendition (정리본 제목), not the document title. |
| PV6 | — (owner request, 2026-12-02: "발행 취소를 찾을 수 없습니다. 발행 갱신 기능이 어떤 기능인지 알 수 없습니다. 정리본 재생성 시에는 자동으로 갱신하면 됩니다. 수동으로 갱신할 요소가 없습니다.") | No manual "발행 갱신". A published document has "발행 취소" in the reader, the menus, and the publish view. Updates are automatic. PV7 changed what "발행 취소" does: a withdraw, not a retract. |
| PV7 | — (owner decision, 2026-12-02: "발행을 취소하여도 발행물에 기재된 의견 교환을 방해하거나 고아가 되면 안 됩니다. 발행 취소는 ActivityPub 삭제가 아닌 발행을 취소했다는 제목과 마스킹 처리된 듯한 느낌의 특수문자로 꾸며 기재하고 수정 처리만 합니다. 고유주소도 그대로 남습니다. 문서를 다시 발행하면 다시 ActivityPub에 첫 게시처럼 기재하여 수정합니다.") | "발행 취소" is an edit (`Update`), not an ActivityPub delete. The post gets a title that says the publication was withdrawn and a text of mask characters. The permalink stays. A new publish edits the same post to show what a first post shows. Section 4.6. |

PV-Q1 to PV-Q4 came from agent questions that the owner answered: implement what this document states, and do not extend them.

## 4. Design

### 4.1 PV1: Publish view in place of the list (PV0, PV-Q2, PV-Q4)

- The publish button of the reader (`[data-open-publish]`), the key `p`, and the command `publish` of the article menu and of the context menu open the publish view. They do not open a dialog. Remove `#modal-publish` and `openPublishModal`.
- The publish view replaces the content of the stream column `#pane-stream` (the document list). The tree column and the reader column stay. The reader keeps the same document.
- In the two-panel layout (`body[data-layout="two-panel"]`), while the publish view is open, the stream column takes the full height of `.tt-main-area` and the reader is hidden (it shows the same document).
- Structure, top to bottom (see the prototype):
  1. Head row: button "← 목록" (`synd.kb.publish.back`), the title `📣 발행` or `📣 발행 갱신`, and the document title cut with an ellipsis.
  2. Facts (`dl`): 발행하는 계정 (handle), 받는 곳 (Section 4.3), 정리본 (chips, as now) with the note `synd.kb.publish.renditions_hint`.
  3. "어떻게 보이나" with three tabs (`role="tablist"`, arrow keys move between tabs): "Mastodon 등", "클레어바이블 서버", "공개 주소". Each tab label has a count: other servers = `servers - claire_servers`, Claire servers = `claire_servers`, public = "누구나". No count when the account has no follower.
  4. Notice as a list of three lines (four for an update): 누가 보는가, 무엇이 가는가, 갱신 (only for an update), 지울 때.
  5. Footer row: status text (`role="status"`), "취소", and the primary button `📣 발행` / `📣 발행 갱신`.
- Tab content (from `GET /api/federation/publish-preview`, agent decision PVA6):
  - "Mastodon 등": a post card with the display name, the handle, the title in bold, the abstract (the same cut text as the object `summary`), the permalink, and a link card (host, Open Graph title cut at 100, description cut at 220, preview image or site icon). Caption: Mastodon is the reference; other software can differ.
  - "클레어바이블 서버": the item card of the Claire client (title, the content text, the permalink, the item actions as inactive labels), and the hint that the reader shows the permalink page with the rendition picker, +1, and 의견. When the abstract is longer than 500 characters, the caption tells that it is cut.
  - "공개 주소": a page frame with the permalink, the title, the handle, the rendition chips, the abstract, and the caption "로그인 없이 누구나 본문까지 볼 수 있는 주소입니다".
  - For an update, each tab starts with the line "이미 받은 서버에서는 같은 글이 아래 모습으로 바뀝니다. 새 글로 다시 올라가지 않습니다."
- Rev. 1 planned to copy the cut rules into the browser. Rev. 2 replaced that with the preview route (PVA6), so the server rules stay in one place.
- Close: "← 목록", "취소", `Esc`, and the browser back button. The open view adds `publish={document id}` to the query (`history.pushState`); a reload with this parameter opens the view again when the document is in the current theme and the publish rules permit it, else the parameter is removed with `history.replaceState`. Closing restores the list, the selected row, and the scroll position, and moves the focus to the selected row.
- Opening moves the focus to the title of the view. The view is a `region` labelled by its title.
- `202` from `POST /api/federation/publish`: close the view, read the published documents again (`bridge.onPublished`), show the ticker message as now. An error: stay in the view and show `synd.kb.publish.failed` in the footer status.
- Stage 3 (발행) uses the same view for "발행 갱신". The action "publish" of an item of the client view opens stage 2 with the document and then the publish view (it opened the dialog before).
- The disabled rules of the button do not change (FEDERATION.md Section 7.7).

### 4.2 PV2: `summary` on the published `Article` (PV-Q1)

- The internal object record gets `summary: string | null`. Claire sets it to the abstract text of the content: the same text as the first paragraph of `_published_object_content` (summary cut at 500), HTML-escaped (`&`, `<`, `>`), with no tags. When the document has no summary (the content uses the title), `summary` is null.
- Rendition objects get the same `summary` (the abstract of the document).
- `sidecar/fedify/src/sidecar.ts` `#article` sets `summary` when the record has it. `internal_api.ts` `objectShape` adds `summary: nullable(str)`.
- Contract: `CONTRACT_VERSION` 1.24 → 1.25 in `src/claire/api/federation_routes.py` and `sidecar/fedify/src/internal_api.ts`.
- The content digest does not change: the summary is already a part of it (`object_content_digest`). Objects published before this change get `summary` at their next update; Claire sends no bulk update (agent decision PVA1, Section 5).
- The object path `/ap/objects/{id}` gives the same `summary` as the delivery.

### 4.3 PV3: Recipients in the status (PV-Q3)

- `GET /api/federation/status` `followers` gets two fields: `servers` and `claire_servers`.
  - `servers`: the number of distinct actor hosts of the followers, without a follower whose actor, inbox, or shared inbox host a domain block covers (the same rule as `Sidecar.deliveryRecipients`, FEDERATION.md Section 4.4). Rev. 2: the actor host, not the delivery host, because the user counts servers of people.
  - `claire_servers`: the number of those hosts that are this server or are in `kf_known_servers` with `software_name` `claire-bible`. A Claire server that this server does not know yet counts as another server (agent decision PVA2).
- The publish view reads the status when it opens (the page has it already; read it again so the numbers are current).
- No follower: the row says `synd.kb.publish.recipients_none` ("팔로워가 아직 없습니다. 지금은 공개 주소에서만 보입니다.").

### 4.4 PV4: `summary` of an `Article` in the Claire client (consequence of PV-Q1)

- An item whose `type` is `Article` and that is not `sensitive`: its `summary` is not a content warning. The rule `warned` becomes `item.sensitive or (bool(item.summary) and item.object_type != "Article")` in `_item_view`, and the same rule in `renderList` and `entryHtml` of `syndication_client.js`.
- The list text of such an item is the content text (as for an item without a summary). The summary is not shown a second time.
- Other types keep the old rule. A remote `Article` with `sensitive: true` keeps the warning.

### 4.5 PV5: The first line is the rendition title (owner request)

- The title of a rendition is the level-0 heading (`= Title`) of its AsciiDoc body before other content. Comment lines (`//`) and attribute entries (`:name:`) before the heading are skipped. Its inline marks are removed (`clean_plain_summary`). Code: `document_renditions.body_title` and `published_title`.
- `name` of the document object is the title of the 대표 정리본 body (`documents.detail`); `name` of a rendition object is the title of its own body. A body without such a heading gives the document title.
- `content` uses the same first line when the document has no summary.
- Rev. 3 (2026-12-02, owner report): `summary` is HTML, not plain text: each paragraph of the abstract in `<p>…</p>`, a single line break as `<br>` (`published_abstract_html`). Mastodon joins the title, `summary`, and the link of an `Article` and reads the result as HTML, so a plain `summary` became text outside a paragraph. `content` has the same paragraphs.
- The content digest has the first line, and `dbm.set_document_detail` compares it, so a new title of the 대표 정리본 body sends an `Update` (agent decision PVA7).
- The User Home timeline, the local timeline items, and the opinions view use the same first line (`federation_routes.published_object_text`).
- The link card of other servers keeps the Open Graph title of the share page (the document title). PV5 changes only the first line of the post.

### 4.6 PV7: 발행 취소 is a withdraw, not a retract (owner decision)

Two concepts have two terms. A **withdraw** is the 발행 취소 of the owner: an edit, and the object stays. A **retract** is a removal with a `Delete` and a tombstone: only the privacy triggers do it (a theme becomes private, a document is purged or merged away, a theme is deleted, an account is purged; [`FEDERATION.md`](../implementation/FEDERATION.md) Section 8.5). PV7 does not change the privacy triggers: content that must not be public gets a real removal.

Purpose: a withdraw must not disturb the exchange of opinions on the publication, and no opinion must lose the post that it answers.

1. Data: `federation_objects.withdrawn_at` (`claire.db` version 67; NULL for a published object). The object row, the rendition object rows, the +1 marks, the reactions, the quote records, and the opinions stay.
2. The delivery is an `Update` of the same `Article` (the `update` task). Its record, and the record of each rendition object: `name` is the catalog key `federation.withdrawn.name` ("발행을 취소했습니다", "Publication withdrawn") in the locale of the account, with the locale rule of the automatic notice; `summary` is one paragraph of mask characters (`<p>▒▒▒▒▒▒▒▒▒▒▒▒ ▒▒▒▒▒▒▒ ▒▒▒▒▒▒▒▒▒▒<br>▒▒▒▒▒ ▒▒▒▒▒▒▒▒ ▒▒▒▒▒▒</p>`); `content` is that paragraph and then the link paragraph to the permalink; `url`, `published`, and the counters do not change; `updated` is the time of the withdraw. The local views of the own object show the same text.
3. A withdrawn object exists, but it is not a publication. "Exists": the object path, the permalink page and its 의견 tab, the `replies`, `likes`, `shares`, and +1 collections, inbound replies, likes, boosts, and quote requests, the fetch and the daily refresh of the opinions, and the hourly run (it keeps the opinions). "Is published" (a withdrawn object does not count): the outbox collection, the User Home timeline, the published list and the stage 3 count of `/syndication`, the publish preview (`published` false, `object_id` null), the source index, the `renditions` collection (no item), the body route (404; the readers of the body get the `Delete` of the knowledge outbox), the renditions of the same source on this server, and a new +1.
4. A second withdraw changes nothing and makes no task. While the object is withdrawn, a change of the document or of its renditions sends nothing.
5. A new publish of the document clears `withdrawn_at` and sends an `update` task: the same object ID and the same `published` time show the content of the document again, and the rendition objects match the renditions again.
6. Routes: `POST /api/federation/withdraw` and `POST /api/v1/federation/withdraw` (body `{"object_id"}`; 202 `{"withdrawn": true, "object_id", "task": {"id", "kind": "update"}}`), with the caller rules of the old retract routes. The old routes `…/retract` do not exist.
7. View: the Korean labels stay "발행 취소"; the English label is "Withdraw". The notice of the view of a published document tells that the post changes to "발행을 취소했습니다" with masked text, that its opinions, likes, and boosts stay, and that a new publish gives the same post its content back (`synd.kb.publish.notice.withdraw_effect`, `notice.withdraw_keeps`). After a withdraw the document shows as not published, with the button "발행".
8. PV7 replaces these older rules for the 발행 취소 of the owner; they apply to a retract of a privacy trigger as before: "a retract of the object deletes its opinions" and "a retract deletes the +1 marks" ([`DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md`](DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md) Sections 5.11 C4 and 5.12 rule 14), and "a new publish makes a new object ID".

## 5. Agent decisions (2026-12-02)

| ID | Decision | Reason |
| :--- | :--- | :--- |
| PVA1 | No bulk `Update` of objects published before PV2. | A bulk update sends one activity per object to all followers; the gain (the abstract on Mastodon for old posts) is small. The next update of each document sends it. |
| PVA2 | `claire_servers` counts only hosts in `kf_known_servers` with `claire-bible`. | No other record tells the software of a follower host; a new fetch only for this count is not worth the network requests. |
| PVA3 | `publish={id}` in the query, back button closes the view. | A view that replaces the list is a navigation state; users expect "back" to return to the list. |
| PVA4 | Two-panel layout hides the reader while the view is open. | The stream area is at most 48 % high in two-panel mode, too small for the previews; the reader shows the same document. |
| PVA5 | PV4 is limited to the type `Article`. | That is the type Claire publishes; other types (for example `Page`) keep the current rule until there is a reason. |
| PVA6 | A read-only route `GET /api/federation/publish-preview` gives the previews (Section 4.1 said "no new route"). | The first line (PV5), the cut abstract, and the link card must be the values that the server sends. A copy of these rules in the browser can drift; the route uses the same functions as the object path and the share page (`published_title`, `published_abstract_paragraphs`, `link_preview_card` through the renderer port). |
| PVA7 | A change of the rendition title sends an `Update`. The digest gets the first line, so each published object gets one `Update` at its next comparison. | The followers must see the same first line as the object path. |

## 6. Work units

| Unit | Content | Tests |
| :--- | :--- | :--- |
| PV2 | `summary` in the object record, sidecar `#article`, contract 1.25 | pytest of the record (summary present, null without summary, HTML escape, cut at 500); sidecar `deno task test` for `#article` with and without `summary`; `tests/test_fedify_sidecar.py` real sidecar: the object path has `summary` |
| PV4 | Client rule for `Article` summary | pytest of `_item_view` (Article + summary → text present, not warned; Note + summary → warned; Article + sensitive → warned) |
| PV3 | `followers.servers`, `followers.claire_servers` | pytest of `account_federation_status` with followers on two hosts, one shared inbox, one blocked host, one known Claire host |
| PV1 | Publish view, removal of `#modal-publish`, query parameter, i18n | E2E: rewrite `e2e/syndication_publish.spec.js` for the view (open with button and `p`, three tabs and arrow keys, counts, `Esc` and back button restore the selected row, publish success closes the view and shows "발행됨", error stays in the view, two-panel hides the reader, reload with `publish=` reopens) |

Order: PV2, PV4, PV3, PV1. PV4 must ship with PV2 or before it: else a Claire server that gets the new object shows the abstract as a content warning.

## 7. Texts (new `ko` / `en` catalog keys)

Removed: `synd.kb.publish.public_note` and `synd.kb.publish.renditions_note`. Added (Rev. 2 also added `view_label`, `preview_failed`, `preview.now`, `preview.edited`, `preview.image`, and `preview.url_pending`, and changed `action_title` to name the rendition title):

| Key | ko | en |
| :--- | :--- | :--- |
| `synd.kb.publish.back` | 목록 | List |
| `synd.kb.publish.recipients_label` | 받는 곳 | Recipients |
| `synd.kb.publish.recipients` | 팔로워 {total}명 · 서버 {servers}곳 | {total} followers · {servers} servers |
| `synd.kb.publish.recipients_claire` | (그 가운데 클레어바이블 서버 {count}곳) | (of these, {count} Claire Bible servers) |
| `synd.kb.publish.recipients_none` | 팔로워가 아직 없습니다. 지금은 공개 주소에서만 보입니다. | You have no followers yet. Now only the permalink shows it. |
| `synd.kb.publish.renditions_hint` | 클레어바이블 서버에서 골라 볼 수 있습니다. | Claire Bible servers let readers choose one. |
| `synd.kb.publish.preview_label` | 어떻게 보이나 | How it looks |
| `synd.kb.publish.preview.other` | Mastodon 등 | Mastodon and others |
| `synd.kb.publish.preview.claire` | 클레어바이블 서버 | Claire Bible servers |
| `synd.kb.publish.preview.public` | 공개 주소 | Permalink |
| `synd.kb.publish.preview.count` | 서버 {count}곳 | {count} servers |
| `synd.kb.publish.preview.anyone` | 누구나 | Anyone |
| `synd.kb.publish.preview.other_caption` | 정리본 제목, 초록, 공개 주소 링크와 링크 카드가 보입니다. Mastodon 기준이며, 다른 소프트웨어는 모습이 다를 수 있습니다. | The rendition title, the abstract, the permalink, and a link card show. This is how Mastodon shows it; other software can show it differently. |
| `synd.kb.publish.preview.claire_open` | 열면 공개 주소 페이지를 그 서버 안에서 보입니다. 그 화면에서 정리본 고르기, +1, 의견을 씁니다. | When opened, the server shows the permalink page. There readers choose a rendition, give +1, and read opinions. |
| `synd.kb.publish.preview.cut` | 초록이 500자를 넘어 낱말 끝에서 잘리고 「…」가 붙습니다. | The abstract is longer than 500 characters: it is cut at a word end and gets "…". |
| `synd.kb.publish.preview.public_caption` | 로그인 없이 누구나 본문까지 볼 수 있는 주소입니다. 다른 서버의 글과 링크 카드는 모두 이 주소로 옵니다. | Anyone can read the full text at this address without sign-in. The posts and link cards on other servers all link here. |
| `synd.kb.publish.preview.update` | 이미 받은 서버에서는 같은 글이 아래 모습으로 바뀝니다. 새 글로 다시 올라가지 않습니다. | Servers that have the post change it to the form below. It does not show as a new post. |
| `synd.kb.publish.notice.who` | 누가 보는가: 누구나. 팔로워의 서버에는 바로 전달됩니다. | Who sees it: anyone. Your followers' servers get it at once. |
| `synd.kb.publish.notice.what` | 무엇이 가는가: 정리본 제목, 초록, 공개 주소. 본문은 보내지 않지만, 공개 주소에서 누구나 본문까지 볼 수 있습니다. | What goes out: the rendition title, the abstract, and the permalink. The full text is not sent, but anyone can read it at the permalink. |
| `synd.kb.publish.notice.update` | 갱신: 이미 받은 서버에서는 같은 글이 새 정리본 제목·초록으로 바뀝니다. 주소는 그대로입니다. | Update: servers that have the post change its rendition title and abstract. The address stays. |
| `synd.kb.publish.notice.remove` | 지울 때: 테마를 비공개로 바꾸거나 문서를 지우면 삭제를 요청합니다. 다른 서버의 삭제는 보장되지 않습니다. 발행 취소는 삭제가 아닙니다. | Removal: a change of the theme to private, or the removal of the document, requests deletion. Other servers do not always delete it. A withdraw is not a deletion. |
| `synd.kb.publish.notice.withdraw_effect` (PV7) | 발행 취소: 받은 서버의 글이 「발행을 취소했습니다」와 가림 표시로 바뀝니다. 삭제가 아니므로 글에 달린 의견·좋아요·부스트는 그대로 남습니다. | Withdraw: on the servers that have the post, it changes to “Publication withdrawn” with masked text. This is not a deletion: the opinions, likes, and boosts of the post stay. |
| `synd.kb.publish.notice.withdraw_keeps` (PV7) | 문서와 공개 주소는 그대로 남습니다. 다시 발행하면 같은 글이 원래 내용으로 돌아옵니다. | The document and its permalink stay. When you publish again, the same post gets its content back. |
| `federation.withdrawn.name` (PV7) | 발행을 취소했습니다 | Publication withdrawn |

The item action labels and the time labels in the previews use the existing keys of the client view.

## 8. Documents updated at implementation

- `docs/implementation/FEDERATION.md`: Section 4.4 (`Article` fields: `summary`), Section 7.7 (the publish view replaces the dialog), Section 7.5 (`followers.servers`, `followers.claire_servers`), the content warning rule of the client view (Article summary), the contract version list.
- `docs/implementation/I18N.md` only if it lists the keys of this area.
- This document: Rev. 2 records the implementation.

## 9. Sources

- Mastodon `app/lib/activitypub/parser/status_parser.rb`: https://github.com/mastodon/mastodon/blob/main/app/lib/activitypub/parser/status_parser.rb
- Mastodon `app/lib/activitypub/activity.rb`: https://github.com/mastodon/mastodon/blob/main/app/lib/activitypub/activity.rb
- Mastodon `lib/sanitize_ext/sanitize_config.rb`: https://github.com/mastodon/mastodon/blob/main/lib/sanitize_ext/sanitize_config.rb
- Mastodon `app/services/fetch_link_card_service.rb`: https://github.com/mastodon/mastodon/blob/main/app/services/fetch_link_card_service.rb
