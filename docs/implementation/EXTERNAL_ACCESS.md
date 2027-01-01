# 웹 접속과 reverse proxy

Claire 웹 서비스는 환경에 따라 두 가지 접속 형태만 지원한다.

- `development`: Docker host의 정확한 IPv4와 port로 직접 HTTP 접속
- `production`: 별도 LAN reverse proxy가 public hostname과 클라이언트 TLS를 담당하고, Claire에는 HTTP로 전달

Claire 컨테이너에 HTTPS를 구성하거나 인증서를 저장하지 않는다. Claire host에서 Let's Encrypt를 실행하는 절차도 이 문서와 현재 구현의 범위가 아니다. 서비스는 hostname의 root(`/`)에 배치하며 subpath 배포는 지원하지 않는다.

## 공통 네트워크 경계

컨테이너 안의 웹 서버는 `0.0.0.0:CB_API_PORT`에서 듣는다. 외부에 공개되는 주소는 Docker port publish의 host 측 `CB_API_BIND`다. `cb-manuscript`는 `CB_API_BIND`를 단일 IPv4로 검사하고 `0.0.0.0`, multicast, hostname과 IPv6를 거부한다. 따라서 컨테이너 listen 주소를 host 공개 범위로 해석하면 안 된다.

`CLAIRE_FQDN`은 링크 생성 및 요청 Host 보안 정책의 기준이다. (기존 `CLAIRE_PUBLIC_URL`은 하위 호환성을 위해 자동 변환된다.) 클레어바이블의 프로덕션은 HTTPS 서비스가 당연하며 상단에 이를 처리하는 보호장치(Sophos Firewall Web Server Protection, Cloudflare 등)가 존재함을 기본으로 하여 동작한다.

| 환경 | 필수 형태 (`CLAIRE_FQDN`) | 자동 도출 Public URL |
|---|---|---|
| development | `<CB_API_BIND>:<CB_API_PORT>` | `http://<CB_API_BIND>:<CB_API_PORT>/` |
| production | `<DNS-hostname>` (예: `claire.example.com`) | `https://<DNS-hostname>/` |

두 환경 모두 canonical authority는 호스트명(또는 개발 authority)으로 관리된다. `CLAIRE_CORS_ALLOWED_ORIGINS`는 path와 wildcard가 없는 정확한 origin의 쉼표 목록이다. 빈 값이면 same-origin만 허용하고, production 목록은 `https` origin만 사용할 수 있다.

개인 지식베이스의 비인증 읽기 허용 여부는 `knowledge_bases.is_public`(v48)으로 제어하며, 숨김 문서(`hidden=1`)와 비공개 KB는 익명 읽기 계층에서 제외되어 `404`로 은닉된다. cross-origin anonymous는 허용하지 않으며, CORS allowlist에 origin을 넣어도 Bearer 요구는 유지된다. (레거시 `CLAIRE_ANONYMOUS_READONLY`는 v48에서 퇴역되었다.)

기존 `.env`/`.env.dev`를 재사용하는 설치에서는 `.env`의 `CLAIRE_FQDN`을 실제 외부 도메인 호스트명(예: `claire.example.com`)으로 직접 설정한 뒤 `./cb-manuscript preflight`를 통과시켜야 한다(프로덕션에서 자리표시자 `claire.example.com`은 거부된다).

애플리케이션은 `Forwarded`와 `X-Forwarded-*`를 신뢰해 scheme, client IP 또는 Host를 바꾸지 않는다. 예외는 로그인 실패 제한의 클라이언트 IP 하나다(아래 「로그인 실패 제한의 클라이언트 IP」). production의 외부 HTTPS 여부는 상단 보호장치의 TLS 오프로딩과 `CLAIRE_FQDN`을 기준으로 결정하며 백엔드 upstream 연결 자체는 내부 HTTP다. 또한 공인 대역 직접 접근 차단을 위해 `CLAIRE_CLOUDFLARE_IPS_ONLY=1` 옵션을 제공한다(상세 내용은 아래 참조).

## Development: IPv4 직접 HTTP

`.env.dev`의 주소와 `CLAIRE_FQDN`을 같은 authority로 설정한다.

```dotenv
CLAIRE_ENVIRONMENT=development
CB_API_BIND=192.168.10.25
CB_API_PORT=8766
CLAIRE_FQDN=192.168.10.25:8766
CLAIRE_CORS_ALLOWED_ORIGINS=
```

```bash
CLAIRE_ENVIRONMENT=development ./cb-manuscript preflight
CLAIRE_ENVIRONMENT=development ./cb-manuscript up
```

브라우저에서는 `http://192.168.10.25:8766/`로 접속한다. 예시 파일의 loopback은 같은 host에서만 접근하는 안전한 초기값이다. 다른 개발 장치에서 접속할 때만 실제 고정 LAN IPv4로 바꾸고 host firewall의 허용 대역도 필요한 개발 LAN으로 제한한다.

## Production: 별도 LAN reverse proxy

권장 흐름은 다음과 같다.

```text
client -- HTTPS / claire.example.com --> external reverse proxy
       -- HTTP / fixed LAN addresses --> Claire host edge:CB_API_PORT
```

Claire host의 `.env`에는 proxy가 도달할 수 있는 고정 LAN IPv4와 사용자가 접속할 `CLAIRE_FQDN`(및 필요 시 `CLAIRE_SITE_DOMAIN`)을 설정한다.

```dotenv
CLAIRE_ENVIRONMENT=production
CB_API_BIND=192.168.10.25
CB_API_PORT=8765
CLAIRE_FQDN=claire.example.com
CLAIRE_SITE_DOMAIN=example.com
CLAIRE_CORS_ALLOWED_ORIGINS=https://portal.example.com
# 외부 reverse proxy의 고정 LAN 주소(아래 「로그인 실패 제한의 클라이언트 IP」).
CLAIRE_TRUSTED_PROXIES=192.168.10.5/32
```

배포 계약은 다음과 같다.

- 운영 환경에서는 `edge` 서비스가 단일 호스트 포트 `CB_API_BIND:CB_API_PORT`를 열고(`api`·`fedify`는 호스트 포트를 열지 않는다), reverse proxy의 upstream은 `http://192.168.10.25:8765`처럼 하나로 고정한다.
- Claire(`edge`)로 보내는 `Host`는 요청의 원래 호스트명(`CLAIRE_FQDN` 또는 역할 호스트)과 정확히 같아야 한다.
- 알 수 없는 hostname을 Claire upstream으로 보내지 않고 proxy의 기본 virtual host에서 거부한다.
- NDJSON 응답을 즉시 전달하도록 response buffering을 끄고 upstream read timeout을 장시간 작업보다 길게 둔다.
- proxy access log에는 query string, `Referer`, `Authorization`과 cookie를 기록하지 않는다. 기존 인증 진입 query가 proxy 로그로 유출되지 않아야 한다.
- Claire host firewall은 `CB_API_PORT`의 source를 reverse proxy의 고정 LAN IP로만 허용한다. Host 검사만으로 backend 직접 접근을 막을 수는 없다.

## Nginx 예시

다음 server block은 외부 reverse proxy에 병합하는 예시다. proxy의 기존 TLS 인증서 설정과 기본 virtual host 정책은 그대로 사용하며 여기서는 인증서 발급·갱신을 다루지 않는다.

```nginx
# Paths that carry a secret token (support bundle, graph bundle, invite, Silvercord, entity) are logged with {token}, as Claire's own access log does.
map $uri $claire_log_path {
    ~^(?<claire_prefix>(?:/@[^/]+)?(?:/kb/[^/]+)?/(support/bundle|support/graph-bundle|invite|silvercord|entity))/[^/]+(?<claire_rest>.*)$ "${claire_prefix}/{token}${claire_rest}";
    default $uri;
}

log_format claire_safe
    '$remote_addr "$request_method $claire_log_path $server_protocol" '
    '$status $body_bytes_sent $request_time';

# http context: 인증 추측과 장시간 worker 고갈을 한 IP가 독점하지 못하게 한다.
limit_req_zone $binary_remote_addr zone=claire_per_ip:10m rate=10r/s;
# /search는 인증 scope에 따라 provider 호출 또는 FTS worker를 소비하므로 별도 한도를 둔다.
limit_req_zone $binary_remote_addr zone=claire_search_per_ip:10m rate=2r/s;
limit_conn_zone $binary_remote_addr zone=claire_conn_per_ip:10m;

upstream claire_backend {
    server 192.168.10.25:8765;
    keepalive 16;
}

server {
    listen 443 ssl;
    server_name claire.example.com;

    # ssl_* directives are owned by this external proxy's existing TLS policy.
    access_log /var/log/nginx/claire_access.log claire_safe;
    client_max_body_size 1m;
    client_body_timeout 15s;

    location = /search {
        limit_req zone=claire_search_per_ip burst=4 nodelay;
        limit_conn claire_conn_per_ip 10;

        proxy_pass http://claire_backend;
        proxy_http_version 1.1;
        proxy_set_header Host claire.example.com;
        proxy_set_header Connection "";
        proxy_set_header Forwarded "";
        # 클라이언트 주소 하나로 바꿔 보낸다. 클라이언트가 보낸 값은 버린다(아래 「로그인 실패 제한의 클라이언트 IP」).
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Host "";
        proxy_set_header X-Forwarded-Proto "";
        proxy_set_header Referer "";

        proxy_buffering off;
        proxy_connect_timeout 5s;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }

    # Media uploads use the body limits of Claire (104 MiB for note and Mastodon API media, 4 MiB for the profile avatar and header), the same as the edge.
    location ~ ^/api/(federation/media|v1/media|v2/media|account/profile/avatar|account/profile/header)$ {
        limit_req zone=claire_per_ip burst=20 nodelay;
        limit_conn claire_conn_per_ip 10;
        client_max_body_size 104m;

        proxy_pass http://claire_backend;
        proxy_http_version 1.1;
        proxy_set_header Host claire.example.com;
        proxy_set_header Connection "";
        proxy_set_header Forwarded "";
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Host "";
        proxy_set_header X-Forwarded-Proto "";
        proxy_set_header Referer "";

        proxy_request_buffering off;
        proxy_connect_timeout 5s;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }

    location / {
        limit_req zone=claire_per_ip burst=20 nodelay;
        limit_conn claire_conn_per_ip 10;

        proxy_pass http://claire_backend;
        proxy_http_version 1.1;
        proxy_set_header Host claire.example.com;
        proxy_set_header Connection "";
        proxy_set_header Forwarded "";
        # 클라이언트 주소 하나로 바꿔 보낸다. 클라이언트가 보낸 값은 버린다(아래 「로그인 실패 제한의 클라이언트 IP」).
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Host "";
        proxy_set_header X-Forwarded-Proto "";
        proxy_set_header Referer "";

        proxy_buffering off;
        proxy_connect_timeout 5s;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }
}
```

같은 proxy의 unmatched/default server는 연결을 거부해야 한다. `$request_uri`는 query를 포함하므로 위 안전 로그에서는 사용하지 않는다. 경로에 비밀 토큰이 있는 라우트는 `$claire_log_path`가 토큰을 `{token}`으로 바꿔 기록한다. 미디어 업로드 location의 104 MiB는 상한이고, 프로필 사진·헤더의 4 MiB 한도는 Claire가 검사한다.

## edge 서비스 및 Fedify 사이드카 단일 포트 라우팅

The Fedify sidecar runs unconditionally on every server (7-service production Compose stack: `api`, `bot`, `refresh`, `recover`, `expand`, `fedify`, `edge`; Rauthy is retired under `BO1`). In `production`, `edge` always runs on the single host port `CB_API_BIND:CB_API_PORT` ([FEDERATION.md](FEDERATION.md) §10.1). Send all requests for the app host (`CLAIRE_FQDN`) and role hosts (`usercontent`, `media`, `prototype`) to that single `http://CB_API_BIND:CB_API_PORT` upstream with the `Host` header preserved.

`edge` (`ops/edge/templates/edge.conf.template`, `ops/edge/claire/routes.conf`) routes requests internally by `Host` and path ([FEDERATION.md](FEDERATION.md) §10):

| Condition (`Host` / Path) | `edge` Internal Target | Notes |
|---|---|---|
| `CLAIRE_FQDN` + `/.well-known/webfinger`, `/.well-known/nodeinfo`, `/nodeinfo/`, `/ap/` | `fedify:8790` (sidecar) | Never forward all of `/.well-known/` (`/.well-known/oauth-protected-resource` and `/.well-known/oauth-authorization-server` belong to Claire `api`). |
| All other paths and role hosts | `data/run/edge.sock` (Claire `api`) | Passes `X-Claire-Edge-Peer` and strips spoofable identity headers. |

- `/.well-known/` prefix requests must not be forwarded wholesale to the sidecar (`ops/edge/claire/routes.conf` matches only `webfinger` and `nodeinfo`). Claire `api` serves both `/.well-known/oauth-protected-resource` and `/.well-known/oauth-authorization-server` (`src/claire/api/oauth.py::build_oauth_routes`).
- 규칙이 틀리면 양쪽 모두 404로 닫힌다. Claire는 연합 경로를 등록하지 않았고, 사이드카는 연합 경로가 아닌 요청에 404를 낸다. 비공개 프로필 계정도 연합 액터이므로 다른 서버가 탐색·팔로우할 수 있으며, `active` 상태가 아니거나 USERNAME이 없는 계정의 액터 경로만 사이드카가 404를 낸다.
- 사이드카는 URL을 Claire가 알려 준 정규 origin으로 만들고 요청의 `Host`를 쓰지 않는다. `Cookie`, `Authorization`, `Forwarded`, `X-Forwarded-For`, `X-Forwarded-Host`, `X-Forwarded-Proto`, `X-Forwarded-Port` 헤더는 사이드카가 읽지 않고 지운다.
- 인박스 경로(`/ap/inbox`, `/ap/actors/{public_id}/inbox`)는 원격 서버의 `POST`를 받는다. 외부 proxy와 WAF는 본문과 `Signature`, `Signature-Input`, `Digest`, `Content-Digest`, `Date`, `Host` 헤더를 바꾸지 않고 전달해야 한다. 서명에 `Host`가 들어가므로 `edge`로 넘기는 `Host`는 원래 호스트(`CLAIRE_FQDN`)여야 한다. 사이드카와 `edge`는 연합 경로 본문을 1 MiB까지만 읽고 넘으면 413을 낸다. 연합 경로에는 캐시를 두지 않는다.
- **DNS for the names of other servers.** In `production` the sidecar refuses each address that is not public when it reads a document of another server, also the key of a signed inbox request (Fedify `validatePublicUrl`; `allow_private_addresses` is off). If the DNS that the containers use gives a private address for the name of another server (split-horizon DNS, for example a Mastodon server on the same LAN), each signed request of that server gets 401, and each follow of it and each delivery to it fails. The operator must make the DNS of the Claire host give the public addresses of the names of other servers: remove the private record of that name for the Claire host (a DNS view or a client rule of the LAN DNS server), or give Docker another resolver (`dns` in `/etc/docker/daemon.json`; this also changes the address of the own name for the self-checks, see `dns_error` and GF18 below). The sidecar log shows this case with the `WARNING` line `signed inbox request refused: the address check refused the key host {host} (Invalid or private address: {address})`, at most one time per hour for each host, and Fedify writes `Disallowed private URL: {URL}` for each refused request: for a key (`fedify.utils.docloader`) and for a delivery (`fedify.federation.outbox`) ([FEDERATION.md](FEDERATION.md) §4.3). To see the address that the sidecar gets for a name: `docker compose exec fedify getent hosts {name}`. The forwarding rules of the reverse proxy do not cause it.
- 사이드카에는 요청 속도 제한(시간당 요청 수)이 없으므로 필요하면 외부 proxy에서 건다. `edge`(`ops/edge/templates/edge.conf.template`)는 느린 클라이언트와 단기 폭주 요청을 막는다: 헤더와 본문 읽기 시간 제한 15초, 클라이언트(피어 주소와 `X-Forwarded-For`의 마지막 주소)마다 진행 중 요청 32개·초당 20회(`burst=60`), 피어 주소마다 진행 중 요청 256개·초당 120회(`burst=240`, 초과 시 429), 업로드 경로 다섯 개를 뺀 Claire 경로의 요청 본문은 끝까지 읽은 뒤 Claire로 보낸다([FEDERATION.md](FEDERATION.md) §10.1).
- `/robots.txt`와 `/sitemap.xml`(`src/claire/api/routes/public_site.py::_canonical_public_base_url`)은 `X-Forwarded-Proto`를 신뢰하지 않고 런타임 설정 또는 환경 정책에서 정규 origin을 계산하며, `/sitemap.xml`의 `<loc>`·`<lastmod>` 값은 XML 이스케이프한다.
- 운영 환경에서 `api`와 `fedify`는 호스트 포트를 열지 않는다. Claire host firewall은 `CB_API_PORT`의 source만 reverse proxy의 고정 LAN IP로 허용하면 된다.
- `CLAIRE_CLOUDFLARE_IPS_ONLY`, `CLAIRE_TRUSTED_PROXIES`는 `edge`가 본 피어 주소(외부 reverse proxy의 주소, `X-Claire-Edge-Peer`)를 기준으로 `api`에서 동작한다.
- 준비 검사 GF6(사이드카가 공개 origin으로 자기 WebFinger 응답을 받는지)과 GF7(공개 origin의 `/.well-known/oauth-protected-resource`가 Claire의 메타데이터인지)이 이 규칙을 양방향으로 확인한다. GF8은 나머지 연합 경로가 경로와 `Host`가 바뀌지 않은 채 사이드카에 닿는지, GF9와 GF10은 실제 전달과 같은 미디어 타입·서명 형식의 `POST`가 통과하는지 확인한다. `./cb-manuscript app server check --federation --json`으로 실행한다.

### 개발 환경 사이드카 직접 접속 및 기존 운영 서버 전환

- **개발(`development`)**: `docker-compose.dev.yml`은 `edge`를 제외하고 `api`에 `CLAIRE_EDGE_LISTENER=0`을 넣어 직접 호스트 포트를 유지한다. 사이드카는 `.env.dev`의 `CB_API_BIND:CB_FEDIFY_PORT`(`.env.dev.example` 기본값 `8791`)로 호스트에 직접 열린다. 아래 Nginx 4경로 발췌는 운영에서 외부 proxy가 직접 분기할 필요가 없는 참고 규칙(`ops/edge/claire/routes.conf`와 동일한 4경로)이며, 개발 스택에서 사이드카 포트(`CB_FEDIFY_PORT`)를 직접 시험할 때만 사용한다.

```nginx
upstream claire_fedify_dev {
    server 127.0.0.1:8791;
    keepalive 16;
}

# 개발 환경에서 edge 없이 직접 사이드카 포트를 붙일 때만 사용하는 참고 규칙
location = /.well-known/webfinger { proxy_pass http://claire_fedify_dev; proxy_http_version 1.1; proxy_set_header Connection ""; }
location = /.well-known/nodeinfo  { proxy_pass http://claire_fedify_dev; proxy_http_version 1.1; proxy_set_header Connection ""; }
location ^~ /nodeinfo/            { proxy_pass http://claire_fedify_dev; proxy_http_version 1.1; proxy_set_header Connection ""; }
location ^~ /ap/                  { proxy_pass http://claire_fedify_dev; proxy_http_version 1.1; proxy_set_header Connection ""; }
```

- **예전 4경로 분리 구성을 쓰던 운영 서버 전환**: `./cb-manuscript update`를 실행하면(예전 `.env`에 남아 있는 `CB_EDGE` 값은 무시된다) `edge`가 항상 켜지고 `fedify` 호스트 포트는 닫힌다. 같은 작업 창에서 외부 reverse proxy의 4개 연합 경로 규칙을 지우고 모든 요청을 `http://CB_API_BIND:CB_API_PORT` 단일 upstream으로 보내도록 바꾼다(예전 사이드카 포트 규칙이 남아 있으면 502가 난다). CDN과 WAF의 봇·미디어타입 차단도 `edge`가 대신 풀어 주지 않으므로 아래 대응표를 함께 확인한다.

### 연합 준비 검사 실패 대응

준비 검사(`./cb-manuscript app server check --federation --json` 또는 콘솔 `/admin/federation`)는 실패한 요청에 누가 응답했는지를 코드로 알려 준다([FEDERATION.md](FEDERATION.md) §7.2.1). 아래 표는 코드별 원인과 고칠 곳이다. Cloudflare 항목의 근거는 Cloudflare 공식 문서다. Sophos WAF 항목은 Sophos 커뮤니티 글에서 온 것이며 이 저장소에서 확인하지 않았다[미검증]. 이 저장소의 테스트는 두 제품을 실행하지 않는다.

| 코드 | 원인 | Cloudflare | Sophos WAF [미검증] | Nginx |
|---|---|---|---|---|
| `cdn_challenge` | 봇 규칙이나 보안 수준이 챌린지 페이지를 냄. 다른 서버는 챌린지에 답할 수 없다 | Bot Fight Mode는 규칙 엔진 밖에서 돌아 skip·allow 규칙이 통하지 않는다. 끄거나, Super Bot Fight Mode로 올리고 연합 경로에 skip 규칙을 둔다. 연합 경로에 Managed Challenge 규칙과 "I'm Under Attack" 모드를 쓰지 않는다 | — | — |
| `cdn_block` | CDN의 WAF 규칙이나 IP 규칙 | Security Events에서 규칙을 찾아 연합 경로를 예외로 둔다 | — | — |
| `cdn_error` | CDN이 원본에 닿지 못함(HTTP 520–530) | 원본 주소, TLS 모드, 원본 쪽 방화벽 | 해당 호스트의 WAF 규칙이 켜져 있는지 | — |
| `intermediary`(`POST`, GF9·GF10) | WAF가 미디어 타입 `application/activity+json` 또는 `application/ld+json`의 `profile` 매개변수를 거부(OWASP CRS 920420·920470·920600 계열) | — | WAF 로그에서 규칙 ID를 찾아 앱 호스트 규칙의 "Skip filter rules"에 넣는다 | — |
| `intermediary`(그 밖) | 차단 페이지, 로그인 페이지, URL 변형 | — | 연합 경로에 static URL hardening·form hardening을 쓰지 않는다 | — |
| `answered_by_claire` | 연합 경로 규칙이 없음 | Tunnel이면 ingress에 네 경로 규칙 | Path-specific routing으로 네 경로를 사이드카 서버에 보냄 | 위 `location` 네 줄 |
| `answered_by_sidecar` | Claire 경로가 사이드카로 감(`/.well-known/` 전체를 보낸 경우 등) | 경로 규칙을 정확 일치로 | 같음 | `location = /.well-known/webfinger`처럼 정확 일치 |
| `path_changed` | 규칙이 경로 앞부분을 지움 | — | Path routing이 전체 경로를 유지해야 한다 | `proxy_pass`에 URI 부분을 붙이지 않는다 |
| `host_changed` | proxy가 `Host`를 upstream 이름으로 바꿈 | — | "Pass host header"를 켠다 | `proxy_set_header Host $host` |
| `signed_signature_invalid` | proxy가 본문이나 서명 헤더를 바꿈. 한 형식만 실패하면 `Signature-Input`·`Content-Digest` 헤더를 지우는지 본다 | 연합 경로에 본문 변환을 쓰지 않는다 | 연합 경로에 콘텐츠 재작성을 쓰지 않는다 | `sub_filter`·본문 변경 없음 |
| `inbox_body_too_large` | 본문 한도가 1 MiB보다 작음 | 요금제 한도 확인 | 보호 정책의 본문 한도 | `/ap/`에 `client_max_body_size 1m` 이상 |
| `answer_not_live`, `sidecar_other` | 사이드카 앞의 캐시가 오래된 응답을 줌(또는 사이드카가 두 개) | 연합 경로에 "Cache Everything" 규칙을 두지 않는다 | — | 연합 경로에 `proxy_cache` 없음 |
| `dns_error`, `tls_error`, `connect_error`, `probe_timeout` | 서버에서 자기 공개 주소로 가는 경로(hairpin)가 안 됨 | — | 공인 주소에 대한 NAT loopback, 또는 내부 DNS가 WAF 주소를 주게 함 | — |
| GF18 `public_host_private` | 내부 DNS나 hosts 파일이 공개 이름에 사설 주소를 줌. 검사가 CDN을 거치지 않아 다른 서버와 결과가 다를 수 있다 | — | — | — |

GF18이 실패했거나 CDN을 쓰면 다른 망의 컴퓨터에서 바깥 검사를 실행한다. 이 스크립트는 `curl`만 쓰고 주어진 origin에만 요청하며 파일을 쓰지 않는다([FEDERATION.md](FEDERATION.md) §7.2.3).

```bash
sh ops/federation_outside_probe.sh https://claire.example.com
```

---

## 인증 계층 및 접근 권한 제어 (Authentication & RBAC)

Claire Bible은 시스템 소유자(Owner), 쓰기(Write), 읽기 전용(Readonly), 익명 사용자(Anonymous)로 구성된 4단계 역할 기반 접근 제어(RBAC)를 제공한다.

| 역할 (Scope) | 자격 증명 (토큰 / 헤더) | 기본 테마 (`seq=0`) | 추가 테마 (공개) | 추가 테마 (비공개) | 테마 관리 (생성/수정/삭제) |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **시스템 관리자 (`owner`)** | 내장 OAuth 2.1 `owner` 또는 브라우저 세션 쿠키 (`claire auth`·텔레그램 `/web`·`cb_...`·`CLAIRE_INJECT_TOKEN`은 퇴역) | 읽기 / 쓰기 | 읽기 / 쓰기 | 읽기 / 쓰기 | 가능 (`define`, `update`, `delete`, `/account/mcp`) |
| **Write (`write`)** | OAuth 2.1 `write` 스코프 토큰 (`/oauth/authorize`·`/device`; `claire token create`는 퇴역) | Personal knowledge base: read, ingest, regenerate, publish | Shared knowledge base: read, contributions | — | No |
| **읽기 전용 (`readonly`)** | OAuth 2.1 `readonly` 스코프 토큰 (텔레그램 `/webro`·`cb_...`·`CLAIRE_READONLY_TOKEN`은 퇴역) | 읽기 전용 | 읽기 전용 | 읽기 전용 | 불가 |
| **익명 사용자 (`anonymous`)** | 자격증명 없음 (`knowledge_bases.is_public=1`) | 공개 읽기<br>(숨김 문서 제외) | 공개 읽기<br>(숨김 문서 제외) | **404 Not Found**<br>(존재 은닉) | 불가 |

### The scope `write`
- **Issue**: Built-in OAuth 2.1 authorization (`/oauth/authorize` or `/device` with scope `write`, managed on `/account/mcp`). OAuth 2.1 replaces retired legacy `claire token create`, `/tokens`, `/token create`, `/webco`, and `collaborator` sessions (`BO1`, `ER7`, `SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md` Section 6.6).
- **Rights**: a `write` credential reads, ingests into the personal knowledge base of its account, regenerates there, and publishes. It gets 403 for review, curation, maintenance, settings, and each other decision of the person. Details: [`THEMES.md`](THEMES.md) §4.1.
- **인증 헤더**: API 호출 시 `Authorization: Bearer <token>` 또는 Same-Origin 세션 쿠키(`Cookie: claire_session=...`)를 전달한다(공개 `X-Session` 헤더는 `RC5`에서 제거됨).
- **Syndication UI (`/syndication`)**: 루트 전용 `_system("read")` 규칙이다. 1단계 시각 검토용 `public` 규칙은 해제했다([`ACCOUNTS.md`](ACCOUNTS.md) §11). 옛 `/prototype/syndication` 라우트는 지웠다(RD20). 이제 404이고, 예시 데이터만 쓰는 프로토타입은 `prototype` 역할 호스트가 준다(아래 "서브도메인 역할 호스트").

---

## 멀티 테마 웹/API 접근 정책 (Multi-Theme Access Policy)

다중 지식 베이스 모드는 항상 켜져 있으며(`CLAIRE_MULTI_THEME`은 퇴역), 요청별로 대상 지식 베이스를 명시적으로 지정하여 `kb_id`로 파티셔닝된 지식 데이터를 조회 및 적재할 수 있다.

### HTTP 요청 시 지식 베이스 지정 방식 (CT23)
1. **경로**: `/themes/{number}/…`(네트워크 모드 `/@{u}/themes/{number}/…`). 고정이 없으면 계정의 개인 지식 베이스다.
2. **`kb` 매개변수(번호)**: 네임스페이스가 없는 라우트와 MCP 읽기 도구에 필수다. 없으면 400 `kb_required`.
3. 폴백은 없다. 옛 `X-Claire-Theme` 헤더와 `?theme=`는 무시한다.

### 비공개(Private) 테마의 Fail-Closed 보안
- 테마의 가시성이 `is_public: false`로 설정된 경우, 인증되지 않은 익명 사용자가 해당 테마로 접근하면 보안상 테마의 존재 자체를 은닉하기 위해 `403 Forbidden` 대신 **`404 Not Found`**를 반환한다.
- `owner`, `write`, `readonly` 자격증명을 지닌 사용자에게만 테마 메타데이터와 지식그래프가 노출된다.

### Web UI 상태 동기화
- 지식 베이스 선택기는 지식 베이스의 경로로 페이지를 옮긴다(`switchKnowledgeBase` → `kbHomePath`). 선택은 `localStorage`가 아니라 경로가 기억한다.

---

## MCP (Model Context Protocol) 연동

외부 AI 에이전트(Google Antigravity, Cursor 등 OAuth 2.1 / Streamable HTTP 클라이언트)에서 지식베이스를 조회하고 개인 지식베이스에 클라이언트 추출을 수행할 수 있도록 `/mcp` HTTP 엔드포인트를 제공한다.

- **엔드포인트**: `POST /mcp` (Streamable / Stateless HTTP JSON-RPC)
- **인증**:
  - **Built-in OAuth 2.1 Authorization Server (`BO1`–`BO9`, `src/claire/api/oauth.py`, `src/claire/api/oauth_cimd.py`)**: Serves RFC 9728 Protected Resource Metadata (`GET`/`HEAD /.well-known/oauth-protected-resource` and `/.well-known/oauth-protected-resource/mcp`, including `resource_name` via `mcp_display_name(CLAIRE_SITE_NAME)` defaulting to `"Claire Bible MCP"`), RFC 8414 Authorization Server Metadata (`/.well-known/oauth-authorization-server`), SSRF-safe CIMD (`client_id_metadata_document_supported: true`), RFC 7591 DCR (`/oauth/register`), PKCE `S256` + RFC 9207 `iss` + RFC 8707 `resource` binding (`/oauth/authorize`, `/oauth/token`), RFC 7009 `/oauth/revoke`, and RFC 8628 Device Flow (`/oauth/device_authorization`, `/device`). Access and refresh tokens are high-entropy opaque tokens stored strictly as `sha256:` digests in `claire.db::oauth_tokens`. A loopback `redirect_uri` (`http://127.0.0.1`, `http://[::1]`, `http://localhost`) matches a registered URI of the same host with a different port (RFC 8252 Section 7.3; Claude Code and Claude Desktop register `http://localhost/callback` without a port), and the consent page adds that loopback target to its CSP `form-action` directive so that the browser follows the redirect after approval (`oauth_cimd.loopback_form_action_source`, `security.FORM_ACTION_SOURCE_STATE_KEY`). Each refused `/oauth/authorize` and `/oauth/token` request writes a line `oauth refusal ... error=... description=... client_id=... redirect_origin=...` to the `claire.api.oauth` log (in `api.log` of a support bundle), without the code challenge, the state, or a token. Active grants are listed and revoked at `/account/mcp` via `/api/me/oauth/grants` (and `/api/v1/me/oauth/grants`), and `/account/mcp` also provides setup links for `CLAIRE_AGENT_MARKETPLACE_REPO` (`fofwisdom/claire-agents`).
  - **수동 정적 토큰 (`Retired`, `ER7`)**: 과거 수동 Bearer 토큰(`cb_...`, `CLAIRE_INJECT_TOKEN`, `CLAIRE_READONLY_TOKEN`, `api_tokens.json`, `claire token create`, `/tokens`)은 모두 퇴역·제거되었다(HTTP `404`). Same-Origin 쿠키 세션 및 OAuth 2.1 Bearer 토큰만 지원된다.
  - 미인증 또는 무효 토큰 요청 시 표준 MCP HTTP 사양(RFC 6750 / RFC 9728)에 따라 `401 Unauthorized` (`WWW-Authenticate: Bearer`) 반환.
- **제공 툴셋 (20종, 서버 `mcp_display_name(CLAIRE_SITE_NAME)` 기본 `"Claire Bible MCP"` v0.2.0, `<domain>_<action>` + `ToolAnnotations`)**:
  - 읽기 11종(`kb` 필수 — `kb="personal"` 또는 `kb_list()`의 18자리 번호, `CT23`): `kb_list`, `kb_overview`, `layer_list`, `bridge_list`, `entity_search`, `entity_get`, `graph_neighbors`, `graph_path`, `graph_context`, `doc_list`, `doc_get`
  - 기여·신디케이션 2종: `contrib_candidates` (읽기), `contrib_submit` (`write` 스코프, `document_ids`, `theme`/`remote_kb`)
  - 클라이언트 주도 추출 7종(`AE5`, 개인 KB 전용 `CT4`): `extract_spec` (읽기; `workflow`, `staging_limits`, `lease_policy`, `conflict_recovery` 포함), `extract_stage` (`write`, URL·텍스트·`content_base64` 파일), `extract_queue` (`write`), `extract_claim` (`write`, `claim_token`으로 임대 갱신·OAuth `client_id` 자동 추론, `force=True`로 동일 계정 활성 임대 인수), `extract_release` (`write`, 동일 계정 활성 임대 명시 해제·선택적 `claim_token` CAS 검사), `extract_read` (`write`, 격리 서브에이전트 전용), `extract_submit` (`write`)

### 공식 에이전트 마켓플레이스 (`fofwisdom/claire-agents` 및 OAuth 2.1, Option A; 버전 정본: `agent_plugins/marketplace.toml`)

원격 `/mcp` 서버는 클라이언트 전역 설정(`~/.gemini/config/mcp_config.json`의 `"claire"`, `claude mcp add --transport http --scope user claire <url>`, 또는 `codex mcp add claire --url "<url>"`)으로 1회 등록하고, 본체 저장소 `agent_plugins/` 소스를 각 타깃의 `client.toml` `[adapter]` 선언과 `scripts/build_agent_marketplace.py` 적합성 게이트 및 GitHub Actions로 검증·동기화해 전용 공개 저장소(`fofwisdom/claire-agents`)로 `claire` 플러그인(`plugins/antigravity/claire/`, `plugins/claude/claire/`, `plugins/codex/claire/`)만 분리 배포한다 (플러그인 내부에 `mcp_config.json`을 두지 않아 업그레이드 시 사용자의 서버 URL을 덮어쓰지 않음; GitHub Releases `.zip`/`.tar.gz` 루트 접두사 `claire/` + `SHA256SUMS` + GUI 우선 설치 가이드 `docs/{antigravity,claude,chatgpt}.{ko,en}.md`, `.claude-plugin/marketplace.json`, `.agents/plugins/marketplace.json`). 모든 클라이언트는 통합 `claire` + 3개 하위 명령(`ingest`·`regenerate`·`query`) 체계를 공유하며, Antigravity와 Codex는 단일 라우터 스킬 `skills/claire/SKILL.md`(`claire ingest`/`claire regenerate`/`claire query`, Codex는 `$claire ...`)를, Claude는 `skills/{ingest,regenerate,query}/SKILL.md`(`/claire:ingest`, `/claire:regenerate`, `/claire:query`)와 `skills/extract-runner/SKILL.md`(`user-invocable: false`, `context: fork`, `agent: claire:extractor`) 및 `PreToolUse` 가드(`hooks/hooks.json`)를 사용한다. Codex 번들은 `.codex-plugin/plugin.json`(`interface.displayName` `Claire Bible`, 브랜드 아이콘 `assets/icon.png`·`assets/logo.png`), `skills/claire/SKILL.md`, `skills/claire/agents/openai.yaml`(스킬 표시 이름 `Claire Bible`과 아이콘 `skills/claire/assets/icon-small.svg`·`icon-large.png`), `skills/claire/references/extractor.md`, `agents/claire-extractor.md`, `agents/claire-extractor.toml`(`features.shell_tool = false`), `rules/AGENTS.md`, `README.md`를 포함한다. Codex 플러그인으로 설치되는 것은 `skills/`뿐이다: 스킬은 `claire` MCP 도구가 없으면 Codex 설정의 서버 추가 절차(**Settings -> MCP servers -> Add server** -> **Restart** -> **Authenticate**)를 안내하고, 추출 서브에이전트를 `references/extractor.md`로 띄운다. `agents/claire-extractor.toml`과 `rules/AGENTS.md`는 이용자가 직접 넣는 선택 보강이다(Codex는 사용자 정의 에이전트 파일의 `sandbox_mode`를 적용하지 않는다).  ChatGPT 웹·데스크톱 일반 채팅은 격리 에이전트가 없어 `readonly` 커스텀 커넥터만 안내한다. `/account/mcp`는 Claude용 빠른 설정 문구(`#pref-mcp-claude-prompt`), 가이드 링크(`#pref-mcp-claude-guide`), 터미널 명령(`#pref-mcp-claude-setup`)과 ChatGPT (Codex)용 서버 연결 주소(`#pref-mcp-chatgpt-url`, Codex 설정의 서버 추가 절차 설명 포함), 가이드 링크(`#pref-mcp-chatgpt-guide`), 터미널 명령(`#pref-mcp-chatgpt-setup`)을 제공한다(공통 사양: [`AGENT_CLIENT_COMMON_SPEC.md`](../design/AGENT_CLIENT_COMMON_SPEC.md), Claude 설계: [`CLAUDE_AGENT_CLIENT_DESIGN.md`](../design/CLAUDE_AGENT_CLIENT_DESIGN.md), ChatGPT/Codex 설계: [`CHATGPT_AGENT_CLIENT_DESIGN.md`](../design/CHATGPT_AGENT_CLIENT_DESIGN.md)). `/account/mcp`에서는 Antigravity 채팅창에 바로 붙여넣을 수 있는 빠른 설치 문구(`#pref-mcp-antigravity-prompt`), 현재 로케일에 맞춘 설치 가이드 링크(`#pref-mcp-antigravity-guide`), 그리고 직접 설치용 `mcp_config.json` 내려받기 버튼(`#pref-mcp-download-mcp-config`)을 제공한다. 로그인은 Antigravity의 `Customizations -> Installed -> MCP Servers -> claire`에서 수행하며, 첫 MCP 도구 실행 시 뜨는 `Allow using this MCP tool?` 창 안내도 포함한다. Antigravity 번들은 `plugin.json`(`suggestedPrompts` 최대 3개), `rules/AGENTS.md`, `agents/claire-extractor.md`, `skills/claire/SKILL.md`, `assets/logo.svg`, `README.md`를, Claude 번들은 `.claude-plugin/plugin.json` (`displayName` `Claire Bible`, 브랜드 아이콘 `assets/icon.png` 512x512 PNG), `agents/extractor.md` (`tools` 없음, `disallowedTools`로 내장 도구 차단), `skills/ingest/SKILL.md` (`/claire:ingest`), `skills/regenerate/SKILL.md` (`/claire:regenerate`), `skills/query/SKILL.md` (`/claire:query`), `skills/extract-runner/SKILL.md` (내부 포크 러너), `hooks/hooks.json` (fail-closed `PreToolUse` 가드 2개: `extract_read` 격리 및 추출 도구 9종 허용 목록; 도구 기반 서버 탐색으로 서버 이름 무관 동작), `README.md`를 포함하며 비밀키는 포함하지 않는다:

```json
{
  "mcpServers": {
    "claire": {
      "url": "https://claire.example.com/mcp"
    }
  }
}
```

### Cursor (`.cursor/mcp.json`, OAuth 2.1)

```json
{
  "mcpServers": {
    "claire": {
      "url": "https://claire.example.com/mcp"
    }
  }
}
```
 
 자세한 REST API 엔드포인트 호출 및 MCP 툴셋/OAuth 2.1 연동 상세 가이드는 [API_AND_MCP_GUIDE.md](API_AND_MCP_GUIDE.md)를 참고한다. robots.txt, sitemap.xml, 공유 페이지 메타데이터, GA4 태그는 [PUBLIC_SITE.md](PUBLIC_SITE.md)에 있다.
 
## Support Bundle (RCA 및 진단 번들)

시스템 상태, 프로바이더 텔레메트리, 인박스 실패 내역 및 특정 문서 추적 정보를 zstd 압축 아카이브(`.tar.zst`)로 안전하게 제공하는 엔드포인트이다.

- **생성 엔드포인트**: `POST /api/v1/support/bundles` (공개 v1 REST API, `201 Created`, `src/claire/api/v1/support.py::build_support_handlers`) 및 `POST /api/support/bundles` (콘솔 `/support/bundles` WebUI BFF, `200 OK`; 옛 `POST /support/bundle`은 `AR10`에서 퇴역·제거된 구 별칭으로 `404`를 반환한다)
  - **인증**: 내장 OAuth 2.1 `owner` Bearer 토큰(`Authorization: Bearer <OAUTH_ACCESS_TOKEN>`) 또는 Same-Origin 세션 쿠키(`ER1`–`ER9`, `BO1`; `scope: "server"`는 서버 관리자 전용)
  - **본문**: `{"scope": "account", "days": 1, "target": "<optional_share_url_or_doc_id>"}`
  - **응답**: `{"bundle": {"bundle_id": "...", "scope": "account", "link": "...", "days_covered": 1, "expires_at": "..."}}`
- **다운로드 엔드포인트**: `GET /support/bundle/<token>`
  - **인증**: `public` (추측 불가능한 6시간 보안 토큰 기반)
  - **응답 헤더**: `Content-Type: application/zstd`, `Content-Disposition: attachment; filename="..."`
  - **수명주기**: 생성 후 6시간이 지나면 파일 및 레코드가 자동 파기되며 `410 Gone`을 반환한다. 자세한 내용은 [TELEMETRY.md](TELEMETRY.md) §3.5 및 [API_AND_MCP_GUIDE.md](API_AND_MCP_GUIDE.md) §2.4를 참고한다.

## 서브도메인 역할 호스트

P2부터 단일 FQDN 및 역할 호스트(`app`, `usercontent`, `media`, `prototype`) 체계로 전환되었다. 개별 테마 전용 FQDN 입력은 폐지되었다. 옛 테마 FQDN의 308 리다이렉트(`legacy_hosts`)와 그 일몰 시계는 스키마 v75에서 없앴다([SCHEMA_VERSIONING.md](SCHEMA_VERSIONING.md) "v75"). 옛 테마 FQDN은 다른 미등록 호스트처럼 `421`이다.

### 역할 호스트 아키텍처
1. **역할 분리**:
   - `app`: 메인 웹 애플리케이션 및 API (`CLAIRE_FQDN` 기준). 세션 쿠키(`__Host-claire_session`)를 보유한다.
   - `usercontent`: 샌드박스 HTML 렌더링 origin (`CLAIRE_USERCONTENT_FQDN`). 쿠키가 없는 격리 도메인이다.
   - `media`: 미디어 스트리밍 origin (`CLAIRE_MEDIA_FQDN`). 1시간 열람 capability 서명 URL 기반.
   - `prototype`: 관리자용 정적 시각 프로토타입 origin (RD20). 환경 변수나 설정이 없다. 이름은 코드가 `CLAIRE_FQDN`에서 계산한다(`src/claire/api/prototype_host.py::prototype_authority`): 운영은 `prototype.` + `CLAIRE_FQDN`의 등록 도메인이다. 등록 도메인은 `publicsuffixlist` 패키지에 든 Public Suffix List 사본으로 구한다(실행 중 목록을 내려받지 않는다). 예: `cb.claire.example` → `prototype.claire.example`, `claire.example.co.kr` → `prototype.example.co.kr`. `CLAIRE_FQDN`이 IP 주소, `localhost`, 한 레이블이거나 등록 도메인이 없으면 이 역할이 없다. 계산된 이름이 다른 역할 호스트와 같아도 없다. 개발은 app IPv4의 고정 포트 8769다(`DEV_PROTOTYPE_PORT`, 예: `http://127.0.0.1:8769/`). `GET`·`HEAD /`만 목업 데이터 페이지(`src/claire/api/templates/prototype/federation_client_prototype.html`)를 주고 그 밖의 모든 경로와 메서드는 404다. 쿠키를 읽지도 쓰지도 않고, API 경로와 서버 데이터가 없다. 응답 헤더: `X-Robots-Tag: noindex, nofollow`, `X-Frame-Options: DENY`, `Content-Security-Policy`(`default-src 'none'`, inline script·style만 허용, `connect-src 'none'`, `frame-ancestors 'none'`). 계산된 이름이 아닌 호스트는 전처럼 421이다.
2. **도메인 설정**:
   - 운영 환경에서는 모든 역할 호스트가 등록 도메인(`CLAIRE_SITE_DOMAIN`)의 서브도메인이어야 한다. 계산된 `prototype` 호스트는 `CLAIRE_FQDN` 등록 도메인에서 도출한다.
   - 개발 환경에서는 `CB_USERCONTENT_PORT`, `CB_MEDIA_PORT` 포트 기반 authority로 분리된다. `prototype`은 고정 포트 `8769`이고, `docker-compose.dev.yml`이 이 포트를 같은 컨테이너 포트로 연결한다.
   - `usercontent`·`media`·`prototype` origin은 `CLAIRE_CORS_ALLOWED_ORIGINS`에 넣을 수 없다(기동 거부).
3. **HostRouter 라우팅**:
   - `HostRouter`가 인입된 `Host` 헤더를 보고 역할을 판별하여 적절한 하위 앱으로 분기한다.
   - 등록되지 않은 호스트는 `421 Misdirected Request`로 거부된다.
4. **프로토타입 호스트 DNS·proxy 규칙(운영)**: 운영자가 DNS에 `prototype.<CLAIRE_FQDN의 등록 도메인>` 레코드(예: `prototype.claire.example`)를 proxy로 추가하고, TLS 인증서가 그 이름을 덮게 한다. 위 Nginx 예시와 같은 upstream으로 보내는 server block을 하나 더 둔다. `server_name`과 `proxy_set_header Host`는 그 호스트 이름이다. Claire 설정은 바꾸지 않는다.
   ```nginx
   server {
       listen 443 ssl;
       server_name prototype.example.com;
       access_log /var/log/nginx/claire_access.log claire_safe;
       client_max_body_size 1k;
       location / {
           limit_except GET { deny all; }
           proxy_pass http://claire_backend;
           proxy_http_version 1.1;
           proxy_set_header Host prototype.example.com;
           proxy_set_header Connection "";
           proxy_set_header Cookie "";
           proxy_set_header Forwarded "";
           proxy_set_header X-Forwarded-For "";
           proxy_set_header X-Forwarded-Host "";
           proxy_set_header X-Forwarded-Proto "";
           proxy_set_header Referer "";
       }
   }
   ```

## Cloudflare 공인 IP 대역 제한 (`CLAIRE_CLOUDFLARE_IPS_ONLY`)

When `CLAIRE_CLOUDFLARE_IPS_ONLY=1` (default `0`), Claire `api` (`src/claire/api/security.py::is_cloudflare_ip`) restricts public-IP traffic to [Cloudflare's published IPv4/IPv6 CIDR ranges](https://www.cloudflare.com/ko-kr/ips/), returning `403 Forbidden` (`"Direct public IP access is not allowed"`) for non-Cloudflare public peer IPs (checking `X-Claire-Edge-Peer` when served behind `edge`). Private/LAN, loopback (`127.0.0.1`, `::1`), and Docker bridge addresses remain permitted. (Legacy `edge`-level Rauthy `cloudflare_ips.conf` / `CLAIRE_EDGE_CF_ONLY` filtering was retired with Rauthy under `BO1`.)


## 로그인 실패 제한의 클라이언트 IP (`CLAIRE_TRUSTED_PROXIES`)

로그인·재인증·비밀번호 변경의 실패 제한은 `(username, IP)`, `(IP)`, `(username)`을 키로 쓴다([ACCOUNTS.md](ACCOUNTS.md) §7). reverse proxy 뒤에서는 피어 주소가 모두 proxy 주소라 `(IP)` 키 하나를 모든 사용자가 나눠 쓰게 된다.

- **[코드] 판정**(`src/claire/api/security.py`의 `client_ip`): 바로 앞 피어가 `CLAIRE_TRUSTED_PROXIES`(쉼표 구분 CIDR)에 있을 때만 `X-Forwarded-For`를 오른쪽부터 읽어 신뢰 목록에 없는 첫 주소를 쓴다. 그보다 왼쪽 값은 클라이언트가 넣을 수 있으므로 보지 않는다. `CLAIRE_CLOUDFLARE_IPS_ONLY=1`이면 Cloudflare 대역도 신뢰 목록에 들어간다.
- **[코드] 피어 주소를 쓰는 경우**: 목록이 비었을 때(기본값), 피어가 목록 밖일 때, `X-Forwarded-For`가 없거나 여러 줄이거나 항목 하나라도 IP 주소가 아닐 때(포트, 빈 항목, `unknown` 등). 헤더를 추측해 고치지 않는다.
- **[코드]** 잘못된 CIDR(`10.0.0.1/8`처럼 호스트 비트가 켜진 값 포함)이나 빈 항목은 기동 실패다. 단일 주소는 `/32`·`/128`로 쓴다.
- **[코드]** Host·scheme 판정과 `CLAIRE_CLOUDFLARE_IPS_ONLY` 필터는 이 값과 관계없이 피어 주소를 쓴다. `SafeAccessLogMiddleware`(`src/claire/api/security.py::_access_log_client_group`)는 접근 로그에 `client_group`(IPv4 주소 또는 IPv6 `/64` 망)과 인증 `scope`만 추가해 `claire security-audit`(`src/claire/ops/security_audit.py::analyze_access_log_anomalies`)의 이상 탐지에 사용한다.
- 위 Nginx 예시는 `proxy_set_header X-Forwarded-For $remote_addr;`로 클라이언트 주소를 보내고, 위 `.env` 예시는 proxy의 고정 LAN IP(`192.168.10.5/32`)를 `CLAIRE_TRUSTED_PROXIES`에 넣는다. `edge`는 `X-Forwarded-For`를 바꾸지 않고 넘기고, 자기가 본 피어 주소(proxy)를 `X-Claire-Edge-Peer`로 준다. Claire host firewall이 그 proxy만 upstream port에 닿게 해야 한다(위 Production 절).
- **[코드]** `CLAIRE_TRUSTED_PROXIES`가 비면 모든 클라이언트가 proxy 주소 하나를 나눠 쓴다. 이때 한 클라이언트의 실패가 모든 사용자의 로그인을 늦춘다. 그래서 `(IP)` 키의 지연 상한은 30초(`THROTTLE_IP_MAX_DELAY_SECONDS`)로 짧다([ACCOUNTS.md](ACCOUNTS.md) §7). 같은 공유 주소 문제가 초대 코드 제한(최대 60초)과 `/oauth/register`, `/oauth/device_authorization`, `/api/v1/apps`의 분당 한도에도 있다. production에서 이 값이 비면 `./cb-manuscript preflight`가 경고를 출력한다. 설정은 바꾸지 않는다.
- **[코드]** IP를 키로 쓰는 한도(로그인 실패 제한, 초대 코드 제한, 위 세 경로의 한도)는 IPv6 주소를 /64 망 단위로 묶어 센다(`auth_db.rate_limit_address_group`).

## Media 호스트와 CDN 캐싱 정책 (P7)

미디어 파일(이미지, 첨부, 동영상, 프레젠테이션 슬라이드 에셋 등)의 안전하고 격리된 전송을 위해 독립된 `media` 역할 호스트(`CLAIRE_MEDIA_FQDN`)와 `MediaStore`가 도입되었다.

### 1. 스토리지 백엔드 및 불투명 객체 키
- **스토리지 백엔드**: 로컬 파일시스템(`LocalMediaStore`, 기본 경로 `data/media`) 및 S3 호환 오브젝트 스토리지(`S3MediaStore`, AWS S3, Cloudflare R2, MinIO, GCS 지원) 두 가지를 지원한다.
- **불투명 객체 키 (S16)**:
  - 객체 키는 `HMAC(derived_key, f"{account_id}:{sha256(content)}").hexdigest() + ext` 알고리즘으로 파생된다.
  - 키에 `username`, `kb_id`, `doc_id`가 포함되지 않아 싱글 모드의 익명성을 유지하며, 다른 계정이 동일 파일을 보유하고 있는지 추측할 수 없다.
  - 계정 간 중복 제거는 보안상 수행하지 않는다.

### 2. 캐시 및 전송 규칙
- **공개 테마 미디어**:
  - 서명 없는 영구 URL로 제공된다 (`/media/{key}`).
  - 응답 헤더: `Cache-Control: public, max-age=31536000, immutable`.
  - 콘텐츠 주소화 기반이므로 영구 불변 캐싱이 성립한다.
- **비공개 미디어 (Capability 서명 URL)**:
  - 1시간 열람 단위 capability 서명 URL이 강제된다 (`/media/{key}?account_id=...&kb_id=...&visibility_epoch=...&token={exp}.{sig}`).
  - HMAC 서명은 `(account_id, kb_id, visibility_epoch, key, exp)`에 바인딩된다.
  - 응답 헤더: `Cache-Control: private, no-store`.
  - 미디어 스트리밍 및 탐색을 위한 HTTP `Range` 요청(RFC 7233/9110, `206 Partial Content`)을 전면 지원하며 Range 요청 시에도 서명이 유효하게 유지된다.
- **무쿠키 및 CORS**:
  - `media` 호스트는 쿠키를 읽지도 쓰지도 않는다 (`Cookie` 헤더 폐기, `Set-Cookie` 금지).
  - 샌드박스 렌더링 origin(`usercontent`)의 불투명 서브리소스 요청을 지원하기 위해 `Access-Control-Allow-Origin: *` 헤더를 제공한다.

- **원격 미디어 프록시 (FP4-7)**:
  - 연합 클라이언트가 받은 원격 게시물의 이미지·영상·오디오는 `media` 호스트의 `/media/remote/{url_hash}?t={token}`으로만 나간다. 열람자의 브라우저는 원격 서버에 접속하지 않는다.
  - 토큰은 `(account_id, url_hash, exp)`에 바인딩된 1시간짜리 HMAC이다. 토큰이 없거나 틀리면 404다. 공개 경로 `/media/{key}`는 `remote/` 키를 내보내지 않는다.
  - 응답 헤더: `X-Content-Type-Options: nosniff`, `Content-Security-Policy: sandbox; default-src 'none'`, `Cross-Origin-Resource-Policy: cross-origin`, `Cache-Control: private`.
  - `media` 호스트가 없는 설치(개발)에서는 같은 경로가 app origin에 있고 계정 소유자 세션이 필요하다. `usercontent` 호스트만 있고 `media` 호스트가 없으면 본문에 미디어가 나오지 않는다. 세부 규칙은 [`FEDERATION.md`](FEDERATION.md) §21에 있다.

### 3. 무효화 및 수명주기 훅
- 테마의 공개 상태가 비공개로 전환되거나 문서가 소각(purge)될 때:
  1. 테마의 `visibility_epoch`가 즉시 증가한다.
  2. 기존에 발급된 비공개 capability URL은 유효기간 만료 전이라도 즉시 무효화(403)된다.
  3. `register_cdn_invalidator` 훅을 통해 등록된 CDN/프록시 캐시 무효화가 원자적으로 발화된다.

## 적용 확인

development에서는 설정한 IPv4 URL로 직접 접속하고 다른 interface에 port가 게시되지 않았는지 확인한다. production에서는 다음을 각각 확인한다.

1. 올바른 hostname을 통한 HTTPS 요청은 성공한다.
2. 잘못된 Host는 proxy 또는 Claire Bible에서 거부된다.
3. proxy host에서는 Claire Bible HTTP upstream에 접속할 수 있다.
4. proxy 이외의 LAN host에서는 firewall 때문에 같은 upstream port에 접속할 수 없다.
5. 긴 NDJSON 응답이 proxy buffering 없이 순차 전달된다.
6. Claire Bible과 proxy access log에 query string과 인증 정보가 남지 않는다.
7. `CLAIRE_CLOUDFLARE_IPS_ONLY=1` 설정 시 비-Cloudflare 공인 IP 직접 접근이 403으로 차단되고 LAN/사설 접근은 유지된다.
8. 운영에서는 `edge`가 `/.well-known/webfinger`·`/.well-known/nodeinfo`·`/nodeinfo/`·`/ap/`만 사이드카로 보내고, `/.well-known/oauth-protected-resource`는 계속 Claire의 메타데이터를 돌려준다(준비 검사 GF6, GF7).
 