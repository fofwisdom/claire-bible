"""Translation of ActivityPub notes and documents for a reader (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU4).

- ``scripts``: the script rule (what the writing system of a text tells about its language).
- ``markup``: the HTML helpers (marks for parts that stay, plain text through an HTML service, parts of a long body).
- ``providers``: the adapters of the translation services (DeepL, Google Cloud Translation Basic, Azure Translator, LibreTranslate).
- ``sources``: the text of a stored public object for a translation.
- ``service``: the decision, the stored answers, the limits of an account, and the fields of the reply.

The settings of the server are in ``store.translation_settings`` (``claire.db``); the stored answers, the use records, and the setting of each account are in ``store.translations`` (``client.db``). The routes are in ``api.accounts_routes.translation``.
"""
