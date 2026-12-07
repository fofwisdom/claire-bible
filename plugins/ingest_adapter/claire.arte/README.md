# claire.arte

Web adapter for arte.co.kr. The site is a Next.js site that sends an article only in `__NEXT_DATA__` (`props.pageProps.data.data.review`, `.article`, or `.news`) and draws it in the browser. The server HTML has the texts of the site frame (report dialog, rating policy, sharing), which are the same on each page. The adapter makes the document from the page data only.

- Page kinds: `/<section>/review/<type>/<id>`, `/<section>/theme/<id>`, `/<section>/news/<id>`. A page without such an item gives `None`, and the web chain continues.
- Rules for plugins: `docs/design/INGEST_ADAPTER_PLUGIN_DESIGN.md` (rules for code contribution).
- Check: `claire plugin check plugins/ingest_adapter/claire.arte`.
- Tests never use the network.
