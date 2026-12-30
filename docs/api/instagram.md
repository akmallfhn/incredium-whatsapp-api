# Instagram

Endpoint ini menerima verifikasi dan event webhook Instagram Messaging dari Meta. Callback memakai verify token atau signature milik `meta_apps` sesuai `app_id` pada URL. Inbox dashboard Instagram belum termasuk di dokumen ini.

Perubahan pada `ig_chats` disiarkan oleh trigger database ke kanal privat Supabase Realtime `ig:tenant:<tenant_id>:chats` dengan event `chat_changed`. Payload hanya berisi `chat_id`, `conv_id`, `operation` (`INSERT` atau `UPDATE`), `status`, dan `updated_at`; isi pesan tidak dikirim. Jangan mengekspos service role key atau tabel `ig_chats` langsung ke browser.

## `GET /api/v1/webhook/instagram/callback/{app_id}`

Menjawab verifikasi langganan webhook Meta dengan mengembalikan challenge persis seperti yang diterima.

**Method:** `GET`

**Authorization:** `hub.verify_token` yang cocok dengan `meta_apps.webhook_verify_token` untuk `app_id` aktif.

**Request** — field berikut dikirim sebagai query parameter, bukan body JSON.

```json
{
  "hub.mode": "subscribe",
  "hub.verify_token": "token-verifikasi-meta",
  "hub.challenge": "123456789"
}
```

| Field | Type | Required |
|---|---|---|
| `app_id` | string, segmen URL | yes |
| `hub.mode` | string, harus `subscribe` | yes |
| `hub.verify_token` | string | yes |
| `hub.challenge` | string | yes |

**Response** — `200 OK`, body berupa teks biasa tanpa envelope JSON.

```text
123456789
```

**Errors**

| Code | Status | Message | When |
|---|---|---|---|
| 403 | `FORBIDDEN` | `Forbidden` | App tidak aktif/tidak dikenal, mode salah, atau verify token tidak cocok |
| 500 | `INTERNAL_SERVER_ERROR` | kegagalan server | lookup kredensial App gagal |

## `POST /api/v1/webhook/instagram/callback/{app_id}`

Menerima event Meta, menyimpan payload valid ke `ig_webhook_events` sebelum membalas, lalu memproses pesan dari baris tersebut di belakang respons.

**Method:** `POST`

**Authorization:** header `X-Hub-Signature-256` yang diverifikasi memakai `meta_apps.app_secret` untuk `app_id` aktif.

Jika `app_secret` kosong, pemeriksaan signature dilewati untuk pengembangan lokal.

**Request** — contoh ringkas event pesan masuk.

```json
{
  "object": "instagram",
  "entry": [
    {
      "id": "17841405726653026",
      "time": 1569262486134,
      "messaging": [
        {
          "sender": {"id": "12334"},
          "recipient": {"id": "17841405726653026"},
          "timestamp": 1569262485349,
          "message": {
            "mid": "aWdfZAG1faXRlbToxOklHTWVzc2FnZAUlEOjE3ODQx",
            "text": "Halo, saya mau tanya jadwal."
          }
        }
      ]
    }
  ]
}
```

| Field | Type | Required |
|---|---|---|
| `app_id` | string, segmen URL | yes |
| `X-Hub-Signature-256` | string, header signature | yes jika `app_secret` diisi |
| `object` | string, harus `instagram` | yes untuk diproses |
| `entry` | array | no |
| `entry[].id` | string, ID akun Instagram profesional | yes untuk routing tenant |
| `entry[].messaging` | array event pesan | no |
| `entry[].changes` | array event Unified Login | no |

**Response** — `200 OK`, body kosong tanpa envelope JSON.

Payload dengan `object` lain atau body yang bukan JSON tetap dibalas `200` dan diabaikan. Event yang disimpan dapat berisi pesan masuk, echo pesan keluar (`is_echo`), `messaging_seen`, reaction, postback, edit, unsend, dan referral. Tenant ditentukan dari `entry.id` lewat `ig_connections.ig_user_id`. Pesan di-upsert ke `ig_chats` memakai `mid`; percakapan unik per `(ig_connection_id, igsid)`. Pemrosesan melakukan commit per event dan sweeper mengulang event yang tertinggal. `200` berarti payload telah diterima, bukan seluruh pesannya telah selesai diproses.

**Errors**

| Code | Status | Message | When |
|---|---|---|---|
| 401 | `UNAUTHORIZED` | `Invalid signature` | signature tidak cocok saat `app_secret` diisi |
| 403 | `FORBIDDEN` | `Forbidden` | App tidak aktif atau tidak dikenal |
| 500 | `INTERNAL_SERVER_ERROR` | kegagalan server | lookup App atau penyimpanan event gagal |
