# claire.kotra

Fetcher for `dream.kotra.or.kr` report and board detail pages. These pages expose attached PDF files through JavaScript handlers (`fn_fileDown` / `fn_filePreview`) that read `data-atfilesn` attributes instead of direct PDF `<a href>` links. The adapter extracts the true title, publication date, and attached PDF text without site navigation text.

- Page kinds:
  - `/dream/kotra/actionKotraShortUrl/<id>.do` (resolves HTTP/HTML redirects without leaving `dream.kotra.or.kr`, fetches report/board detail targets directly with `meta["short_url"]`, and delegates other targets via `reroute`).
  - `/kotranews/cms/indReport/actionIndReportDetail.do` (`gbn=e02`, falls back to `/cms/frCom/actionPdfViewerPop.do` and `<input id="FILE_URL">`).
  - `/kotranews/cms/news/actionKotraBoardDetail.do` and `actionKotraBoardDownDetail.do` (`gbn=n01`, combines article body and PDF text when the body has 300 or more characters).
- When a detail page declares a PDF attachment and both the download endpoint and viewer fallback fail to return a valid PDF, the adapter raises `FetchError` instead of falling back to the HTML summary.
- When a detail page has no PDF attachment, the adapter extracts the cleaned `.view_txt` body as `source_type="web"`.
- Rules for plugins: `docs/design/INGEST_ADAPTER_PLUGIN_DESIGN.md` (rules for code contribution).
- Check: `claire plugin check plugins/ingest_adapter/claire.kotra`.
- Tests never use the network.
