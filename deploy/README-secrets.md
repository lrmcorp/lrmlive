# Rahasia (aturan 7)

Cara utama: deploy otomatis dengan GitHub Secrets, lihat [DEPLOY.md](DEPLOY.md). Langkah manual di bawah untuk server tanpa GitHub Actions.

Semua rahasia disimpan sebagai file di `deploy/secrets/` di server, **tidak pernah di-commit**
(folder ini ada di `.gitignore`). Izin file: `chmod 600`.

```bash
mkdir -p deploy/secrets && chmod 700 deploy/secrets
printf '%s' 'PARTNER_KEY_DARI_SHOPEE'        > deploy/secrets/shopee_partner_key
printf '%s' 'PUSH_PARTNER_KEY_DARI_SHOPEE'   > deploy/secrets/shopee_push_partner_key  # khusus push, beda dari partner_key
python -m livehost.main gen-key               > deploy/secrets/token_enc_key        # kunci enkripsi token toko
python -m livehost.main hash-password         > deploy/secrets/admin_password_hash  # password dashboard
python -c "import secrets;print(secrets.token_hex(32))" > deploy/secrets/session_secret
printf '%s' 'KUNCI_API_ANTHROPIC'             > deploy/secrets/anthropic_api_key
python -c "import secrets;print(secrets.token_urlsafe(24))" > deploy/secrets/db_password
chmod 600 deploy/secrets/*
```

Token toko Shopee (access/refresh) disimpan terenkripsi (Fernet/AES) di
`data/secrets/shop_tokens.enc` memakai `token_enc_key`. Tanpa kunci itu file token tidak bisa dibaca.

Kalau memakai secret manager cloud (GCP Secret Manager, AWS Secrets Manager, Vault), mount
rahasianya sebagai file dan arahkan variabel `*_FILE` ke sana; kode tidak perlu diubah.
