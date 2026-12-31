# claire.naver_blog

Web adapter for Naver Blog (`blog.naver.com` and `m.blog.naver.com`). PC post URLs return an outer frameset HTML with only an iframe pointing to `PostView.naver`, and PC `PostView.naver` wraps the body inside a layout table that breaks text extraction and drops images. The adapter normalizes post URLs to `https://m.blog.naver.com/{blog_id}/{log_no}` and extracts clean content from the mobile page.

- Supported post URL forms:
  - `https://(m.)blog.naver.com/<blog_id>/<log_no>`
  - `https://(m.)blog.naver.com/PostView.naver?blogId=<blog_id>&logNo=<log_no>` (also `PostView.nhn`)
  - `https://(m.)blog.naver.com/<blog_id>?Redirect=Log&logNo=<log_no>`
- Blog home pages, category pages, and other URLs without a numeric `log_no` return `None`, and the web chain continues.
- Body container priority: `.se-main-container` (SmartEditor ONE), `.se_doc_viewer` / `.se_component_wrap` (SmartEditor 3.0), `#postViewArea` / `#viewTypeSelector` (SmartEditor 2.0).
- Rules for plugins: `docs/design/INGEST_ADAPTER_PLUGIN_DESIGN.md`.
- Check: `uv run claire plugin check plugins/ingest_adapter/claire.naver_blog`.
- Tests never use the network.
