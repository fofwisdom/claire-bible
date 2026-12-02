# Replies and Threads on the User Home Timeline (`USER_HOME_REPLIES_AND_THREAD_DESIGN`)

Rev. 2, 2026-12-02. Status: decided, not implemented. Prototype: [`prototypes/user_home_thread_prototype.html`](prototypes/user_home_thread_prototype.html) (the buttons marked 「결정」 are the decided options). Parent design: [`USER_HOME_ACTIVITYPUB_DESIGN.md`](USER_HOME_ACTIVITYPUB_DESIGN.md).

## 1. Owner request (2026-12-02)

- "유저 홈의 소셜 타임라인의 기본 답글 표시와 게시물 클릭 시 글타래로 보여주기도 프로토타입 만들어주세요."
- Answers to the questions of the prototype:
  - Q1: C.
  - Q2: 오른쪽 칸.
  - Q3: "다른 사람의 답글이 방문자에게 보이는지는 답글 작성자가 정한 공개 범위를 따릅니다."
  - Q4: "답글 모으기는 ActivityPub 구현 공통사항입니다. 답글 수집 찾는 중 화면도 마음에 드네요."
  - Q5 (Rev. 2): "통상의 ActivityPub처럼 호환하면 됩니다. 저는 해당 항목에서 커스터마이즈한 사항을 인지하지 못하고 있습니다. 글타래 응답이 보는 사람마다 다름이 당연합니다."

Q1 to Q5 came from agent questions that the owner answered. Implement what this document states, and do not extend it.

## 2. Facts at the base commit (`a9d16e80`)

1. `GET /@{username}/home-timeline` (`build_user_home_timeline` in `src/claire/accounts/user_home.py`) gives only the posts of the account: its notes and its published documents. It has no replies of other people and no number of replies (USER_HOME_ACTIVITYPUB_DESIGN.md Section 5.6).
2. A note that replies shows only the box "답글: `<code>` address of the parent" (`postItemHtml` in `src/bible/static/js/user_home_ap.js`). A click on a post does nothing. There is no thread view.
3. The opinions (replies and quote posts of the fediverse) exist only for published documents: the page JSON `GET /silvercord/{token}/opinions` refuses a token that is not of a document (`found.kind != "document"`), FEDERATION.md Section 4.7. The store `federation_opinions` (`client.db`) is keyed by the object address, so it can hold the opinions of any object.
4. `federation.opinions.purge_gone_objects` deletes the opinions of each own address whose number is not a document object or a rendition object (`federation_store.owning_object`). Opinions of a note would be deleted by the hourly run. `active_objects` (daily refresh) skips notes for the same reason.
5. The sidecar sends a post to Claire as a post only when it is public: `isPublic` in `sidecar/fedify/src/timeline.ts` is true when `to` or `cc` has `as:Public`. That includes the quiet public form (Mastodon "unlisted": `as:Public` in `cc` only). Followers-only posts and direct messages come without content (`public: false`) and give only a count and an automatic notice (FEDERATION.md Section 22.5). This is the non-goal RD11 of [`FEDERATION_REMOTE_READING_DESIGN.md`](FEDERATION_REMOTE_READING_DESIGN.md) Section 1.2 ("direct messages, and followers-only posts").
6. The stored form does not keep the audience: Claire cannot tell a public reply from a quiet public reply after the store.
7. The opinions page JSON gives remote text only as plain segments (`text_segments`); the formatted body is a sandbox frame (`frame_url`). The owner of an object and an admin can hide an opinion (`POST /api/federation/opinions/hide`), for document objects only.

## 3. Decisions

| ID | Decision | Source |
| :--- | :--- | :--- |
| RT1 | Timeline reply display C: a reply of the account shows "↩ {handle} 님에게 답글" and the first two lines of the parent; an own note that continues an own note shows "↳ 이어진 글"; a parent that cannot be shown gives "원글을 볼 수 없습니다. 지워졌거나 공개 글이 아닙니다."; each post shows its reply count and its first two replies (top level) with "답글 N개 모두 보기 →". | Owner Q1 |
| RT2 | The thread opens in the right column (the place of the Knowledge Base column) when the container is at least 820 px wide; on a narrower container it replaces the timeline, with "← 타임라인". | Owner Q2 |
| RT3 | A reply shows to a viewer only when the audience that its author chose includes that viewer. | Owner Q3 |
| RT4 | The reply fetch (opinions) is a function of every own object, not only of documents: notes too. | Owner Q4 |
| RT6 | Replies follow the audience rules of usual ActivityPub servers: a followers-only reply shows to a viewer that follows its author, a direct reply shows to the actors that it addresses, and the thread answer differs for each viewer. | Owner Q5 |
| RT5 | The thread view shows the state of the fetch ("다른 서버에서 답글을 더 찾고 있습니다. 찾은 답글은 이 자리에 더해집니다.") while a fetch runs, as in the prototype. | Owner Q4 |

### 3.1 RT3 with the data of today, and the open part

What Claire stores now (fact 5) gives this result of RT3:

| Audience of the reply | `to` / `cc` | Who sees it now |
| :--- | :--- | :--- |
| Public | `as:Public` in `to` | Each viewer |
| Quiet public (unlisted) | `as:Public` in `cc` only | Each viewer (agent decision RTA1) |
| Followers only | the followers collection of the author, no `as:Public` | Nobody: Claire does not store the content |
| Direct | mentioned actors only | Nobody: Claire does not store the content |

**Owner decision Q5 (RT6).** Claire follows the usual ActivityPub behaviour: the result of the table above for public and quiet public replies stays, and Section 4.7 (RT-U6) adds followers-only and direct replies for the viewers that their audience includes. The owner did not know that RD11 left these posts out (fact 5).

Scope of the change of RD11 (exactly this, nothing more):

- Changes: a non-public post that replies to an own post (a note or a published object of an account of this server) and that reaches this server by delivery is stored with its content and its audience, and the thread answer and the timeline fields show it to the viewers of Section 4.7.
- Does not change: the composition of followers-only posts and direct messages by accounts of this server, a direct message view of `/syndication`, the store of non-public posts that are not replies to own posts (they keep the count and the automatic notice of FEDERATION.md Section 22.5), and the fetch of non-public posts from other servers (a server actor cannot read them).

## 4. Design

### 4.1 RT-U1: Audience of a stored post

- The sidecar adds `audience` to the normal form of a post (`normalObject`): `"public"` when `to` has `as:Public`, `"quiet"` when only `cc` has it. Contract 1.26 (timeline events, context objects, opinion objects, fill objects).
- `client.db` adds `audience TEXT NOT NULL DEFAULT 'public'` to `federation_timeline_items` and `federation_opinions`. Rows from before the column read as `public` (the old rule stored only public posts; quiet public rows from before the column stay `public`, agent decision RTA2).
- No other behaviour changes in this unit.

### 4.2 RT-U2: Opinions of each own object (RT4)

- `federation_store.owning_object` stays for documents. A new function `own_post(conn, client, number)` gives the kind (`document`, `rendition`, `note`) and the publication time of an own object number, or `None`. A deleted note (`deleted_at`) is `None`.
- `purge_gone_objects` and `active_objects` use `own_post`, so the opinions of a note stay while the note exists, and the daily refresh includes notes.
- A delete of a note (`DELETE /api/federation/notes/{id}`) calls `opinions_store.delete_for_object` for its address in the same transaction as the note change.
- `own_object_public_id` of the internal opinion routes includes notes.
- Ancestors: for an own note that replies, the fetch also reads the parent chain (`inReplyTo`) from the parent of the note, 16 levels at most, public posts only, with the same signed reads and limits as the walk. The sidecar gives these posts with `role: "ancestor"`. Claire stores them in `federation_opinions` with `kind = 'ancestor'`. An ancestor is not an opinion: `opinions_of`, `count_visible_opinions`, the 의견 tab of documents, and the `replies` collection skip `kind = 'ancestor'`. Contract 1.26.
- The hide route accepts an own note: the author of the note and an admin can hide a reply of a note.

### 4.3 RT-U3: Thread answer of the User Home

`GET /@{username}/posts/{post_id}/thread` (public, both server modes, `Cache-Control: no-store`):

| Condition | Response |
| :--- | :--- |
| The account is not an active actor, or `post_id` is not an own note or a published document object of the account | 404 |
| The post is a document of a personal KB that is not public (`is_public` 0) | 404 (the rule of `GET /home-timeline`) |
| Else | 200 with `post` (the item form of `GET /home-timeline`), `ancestors` (oldest first), `replies` (tree order: each reply after its parent; each with `parent`), `counts` (`replies`, `quotes`, `likes`, `shares`), `refresh` (the form of the opinions JSON), `moderation` (owner and admin only), `actions` (the form of the opinions JSON) |

- Each remote entry has the form of an opinion of the opinions JSON: `iri`, `parent`, `local`, `author` (`iri`, `name`, `handle`), `url`, `summary`, `sensitive`, `language`, `published`, `audience`, `text` (segments), `attachments`, `frame_url`. No remote markup.
- The ancestors: the own notes of the chain from `federation_notes`, and the remote posts from the stored ancestors (RT-U2) or, when they are not there yet, from the public timeline items of the account with the same address. A missing parent gives `{"iri", "state": "unavailable"}`.
- The request starts a fetch with the conditions of rule B2 (an object older than 5 minutes, the last fetch older than 15 minutes), as the opinions page does. While the fetch runs, `refresh.status` is `running` and `retry` is 3 seconds.
- RT3: an entry shows only when its `audience` is `public` or `quiet` (Section 3.1). Hidden replies show only for `moderation` callers, with `hidden: true`.
- A reply of a reply keeps its place in the tree. The view indents at most 3 levels; a deeper reply has the indent of level 3.

### 4.4 RT-U4: Reply data in the timeline (RT1)

`GET /@{username}/home-timeline` items get:

- `replies`: the number of visible replies of the post (`count_visible_opinions` with the RT3 rule).
- `reply_preview`: the first two top-level replies, oldest first, in the entry form of Section 4.3.
- `reply_to` (only for an own note that replies): `{"iri", "own": bool, "author"?, "text"?, "state": "available" | "unavailable"}`. `own` true gives "↳ 이어진 글" and no text. The text is the first 200 characters of the plain segments.
- The answer stays the same for each viewer (only public and quiet public entries). The page reads it as now.

### 4.5 RT-U5: View (`user_home_ap.js`, `user_home.css`)

- Timeline post (RT1): the parent line and the two-line parent excerpt above the body (`-webkit-line-clamp: 2`), the reply preview under the body (avatar, name, handle, time, two lines of text) and the link "답글 N개 모두 보기 →", and "↩ 답글 N" first in the stats. The old box with the address is removed.
- A click on a post, on its parent line, or on "모두 보기", and the key Enter on a focused post, open the thread. A link, a button, and a selection of text inside the post do not.
- Thread place (RT2): the container query of `.home-b-grid` (820 px) decides. Wide: the thread replaces the right column (the Knowledge Base panels); the open post in the timeline gets `aria-current="true"` and a mark. Narrow: the thread replaces the timeline. Both have "← 타임라인" (wide: closes the thread and gives back the right column) and the title "글타래" (focus target on open). `Esc` closes. The address gets `?post={id}` with `history.pushState`; back closes; a load with the parameter opens the thread.
- Thread content (prototype): the ancestors with a line between the avatars; the post in a highlighted block with its full time, its counts, and the controls 답글, 좋아요, 부스트 (the controls of USER_HOME_ACTIVITYPUB_DESIGN.md Section 5); "답글 N" and the replies tree; "고유 주소 열기 ↗" (the permalink); the origin label of each remote entry ("다른 서버", "클레어바이블 서버" for a known Claire server); for the owner, "숨기기" / "다시 보이기" on each reply of another account and hidden replies at reduced opacity with "숨김 · 계정 주인에게만 보임".
- Fetch state (RT5): while `refresh.status` is `running`, a status line (`role="status"`) with a spinner (no animation with `prefers-reduced-motion: reduce`) shows the text of RT5; the view reads the thread again after `retry` seconds and adds the new replies in place without a move of the focus.
- The formatted body of a remote entry stays in its sandbox frame (`frame_url`), as in the 의견 tab: the list shows the plain segments; a control "본문 보기" opens the frame.

### 4.6 Texts (new `ko` / `en` catalog keys)

| Key | ko | en |
| :--- | :--- | :--- |
| `home.timeline.reply_to` | {handle} 님에게 답글 | Reply to {handle} |
| `home.timeline.continues` | 이어진 글 | Continued |
| `home.timeline.parent_unavailable` | 원글을 볼 수 없습니다. 지워졌거나 공개 글이 아닙니다. | The original post is not available. It was deleted or is not public. |
| `home.timeline.replies` | 답글 {count} | {count} replies |
| `home.timeline.replies_all` | 답글 {count}개 모두 보기 → | See all {count} replies → |
| `home.thread.title` | 글타래 | Thread |
| `home.thread.back` | 타임라인 | Timeline |
| `home.thread.open_permalink` | 고유 주소 열기 | Open the permalink |
| `home.thread.replies` | 답글 {count} | {count} replies |
| `home.thread.empty` | 아직 답글이 없습니다. | No replies yet. |
| `home.thread.fetching` | 다른 서버에서 답글을 더 찾고 있습니다. 찾은 답글은 이 자리에 더해집니다. | Looking for more replies on other servers. New replies appear here. |
| `home.thread.public_only` | 공개 답글만 보입니다 | Only public replies show |
| `home.thread.hidden_dim` | 숨긴 답글은 흐리게 보입니다 | Hidden replies are dimmed |
| `home.thread.hidden_badge` | 숨김 · 계정 주인에게만 보임 | Hidden · only you see it |
| `home.thread.hide` / `home.thread.unhide` | 숨기기 / 다시 보이기 | Hide / Show again |
| `home.thread.origin_remote` / `home.thread.origin_claire` | 다른 서버 / 클레어바이블 서버 | Other server / Claire Bible server |
| `home.thread.show_body` | 본문 보기 | Show the text |

Remove `home.timeline.reply_label` when the old box goes.

### 4.7 RT-U6: Non-public replies for their audience (RT6)

- Inbound: when a `Create` of a non-public post has `inReplyTo` = an own post, the sidecar sends it with content (not as the reduced event of Section 22.5), with `audience` `"followers"` (the followers collection of the author is in `to` or `cc`) or `"direct"` (else), and with `addressed`: the actor IDs of `to`, `cc`, and the `Mention` tags. Contract 1.27. Claire stores it as a reply opinion of the own post (`federation_opinions`) with `audience` and a new column `addressed_json` (`client.db`). The automatic notice of Section 22.5 is not sent for such a reply.
- Who sees an entry:
  - `public`, `quiet`: each viewer.
  - `followers`: a signed-in viewer of this server whose account follows the author (an accepted follow in `federation_following`), or whose actor ID is in `addressed` (a reply usually addresses the author of the post).
  - `direct`: a signed-in viewer whose actor ID is in `addressed`.
  - No other viewer, also not an admin: this is the rule of usual ActivityPub servers (RT6).
- The thread answer (`GET /@{username}/posts/{post_id}/thread`) and the timeline fields (`replies`, `reply_preview`) apply this rule for the viewer of the request. The answer is `Cache-Control: no-store, private` and `Vary: Cookie`. A viewer without a session gets only `public` and `quiet` entries, the same as before.
- An entry with `audience` `followers` or `direct` has a mark in the view ("팔로워 공개", "멘션한 사람만"), so that the viewer knows that the reply is not public. The opinions page JSON of a document (의견 tab) applies the same rule.
- The walk of the reply fetch (RT-U2) never gets non-public posts; only deliveries bring them.
- Remote `Delete` and `Update` of such a reply change its row as for a public opinion.
- Tests: pytest of the three audiences for an anonymous viewer, a follower of the author, an addressed account, the author of the post when it is not addressed, and an admin; the sidecar test that a non-public reply to an own post comes with content and `addressed`, and that a non-public post that is not such a reply still comes reduced.

## 5. Agent decisions (2026-12-02)

| ID | Decision | Reason |
| :--- | :--- | :--- |
| RTA1 | A quiet public (unlisted) reply shows to each viewer, in the thread and in the preview. | Its author addressed it to `as:Public`; Mastodon shows such replies in a thread to each viewer. Only the public timelines and discovery leave it out, and the User Home is neither. |
| RTA2 | Rows stored before RT-U1 read as `public`. | The audience of old rows is not known; the old rule stored only public and quiet public posts, so each old row is public in the sense of RT3. |
| RTA3 | Ancestors are rows of `federation_opinions` with `kind = 'ancestor'`, not a new table. | The fetch, the lease, the limits, the gone rule, and the hourly purge already exist for this table. |
| RTA4 | The thread answer is one route of the User Home, not a new form of the permalink page. | The permalink page of a note is an open item of [`PERMALINK_UNIFICATION_DESIGN.md`](PERMALINK_UNIFICATION_DESIGN.md); "고유 주소 열기" links to it when it exists. |
| RTA5 | The preview takes the first two replies, oldest first. | The first replies start the conversation; the newest can be a reply to a reply. |

## 6. Work units

| Unit | Content | Tests |
| :--- | :--- | :--- |
| RT-U1 | `audience` in the normal form, contract 1.26, `client.db` columns | Sidecar: `normalObject` gives `public` and `quiet`; contract fixtures; pytest: store and read of the column, old rows `public` |
| RT-U2 | Opinions of notes, ancestors, purge, daily refresh, hide, delete of a note | pytest: a note keeps its opinions through `purge_gone_objects`; a deleted note loses them; `active_objects` includes a note; ancestors are not in counts and not in the 의견 tab; hide of a reply of a note. Real sidecar test (`tests/test_local_federation.py` pattern): a reply of another local account to a note is found by a fetch |
| RT-U3 | `GET /@{username}/posts/{post_id}/thread` | pytest: 404 rules, tree order, ancestors with an unavailable parent, RT3 filter, hidden entries for owner and visitor, `refresh` running |
| RT-U4 | Timeline fields | pytest: `replies`, `reply_preview` (two, oldest first, RT3), `reply_to` (own, other, unavailable) |
| RT-U6 | Non-public replies for their audience (Section 4.7), contract 1.27, `client.db` `addressed_json` | See Section 4.7 |
| RT-U5 | View | E2E (new spec, session name in `e2e/seed_db.py`): wide layout opens the thread in the right column and marks the post; narrow layout replaces the timeline; Esc, back, and reload with `?post=`; "모두 보기" and the parent line open the thread; fetch state line appears and new replies are added; owner hide; no console errors |

Order: RT-U1, RT-U2, RT-U3, RT-U4, RT-U5, RT-U6. RT-U6 needs RT-U1 (the stored audience).

## 7. Documents to update at implementation

- `docs/implementation/FEDERATION.md`: Section 4.7 (opinions of notes, ancestors, purge, non-public replies), Section 22.5 (no automatic notice for a non-public reply to an own post), the contract version list (1.26, 1.27), Section 28 (User Home timeline fields and the thread route).
- [`FEDERATION_REMOTE_READING_DESIGN.md`](FEDERATION_REMOTE_READING_DESIGN.md) Section 1.2: RD11 gets the exception of RT6.
- [`USER_HOME_ACTIVITYPUB_DESIGN.md`](USER_HOME_ACTIVITYPUB_DESIGN.md) Section 5.6: the limit "no number of replies" ends.
- `docs/implementation/WEBUI.md` if it lists the User Home views.
