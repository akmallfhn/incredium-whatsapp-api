# Agents

Agent automation Incredium berjalan di pekerja terpisah dari respons webhook Meta. Database menyimpan pekerjaan dan hasilnya agar proses dapat dilanjutkan setelah restart.

| Agent | Pemicu | Yang diubah |
|---|---|---|
| Balasan WhatsApp | Chat inbound baru, setelah debounce dua detik | `agent_reply_jobs`, `wa_leads.mode`, `wa_chats` outbound; stage pipeline Ailene melalui API Go bila conversation sudah terhubung |
| Ingatan pelanggan | Chat teks yang belum terkirim dari tenant dengan `is_honcho_enabled`; lihat [Ingatan pelanggan](memory.md) | `memory_sync_chats` dan data di Honcho |

SDR Ailene mengirim pesan pembuka dari WhatsApp Business. Echo untuk draf pembuka Ailene yang sama dengan `AILENE_SDR_OPENING_MESSAGE` mempertahankan mode percakapan sehingga lead baru pada mode AI bisa dibalas setelah pesan inbound. Untuk echo staff lainnya, perilaku alih kendali ke mode human tetap berlaku.

Prompt, personality, kondisi transfer, sumber konteks, dan batas operasi Ailene for Business tersedia di [konfigurasi Ailene](ailene/README.md). CS perorangan ada di [konfigurasi Ailene B2C](ailene-b2c/README.md). Pemasangan konfigurasi tidak otomatis mengaktifkan agent.

## Aturan bersama

- Provider berasal dari `llm_provider`, ID model dari `llm_models`, dan API key tetap dari environment. Katalog dikelola modul `app/modules/llm/`; `app/modules/agents/llm.py` adalah factory bersama.
- Panggilan LLM tidak berjalan sebelum webhook menjawab Meta dan tidak memakai session transaksi webhook.
- Kegagalan node LangGraph dicatat di state atau status job tanpa membatalkan penyimpanan chat.
- Token keluaran dibatasi di kode dan perlu dievaluasi terhadap jawaban WhatsApp terpanjang yang realistis.
- Pemeriksaan akhir dan guard tulis berada di SQL agar konfigurasi, mode, atau generasi job yang berubah tidak menghasilkan balasan usang.
- Semua repository, service, dan pekerja dirakit di [app/server.py](../../app/server.py).

## Reasoning DeepSeek

Factory bersama mengirim `thinking.type=enabled` dan `reasoning_effort=high` untuk model DeepSeek, termasuk `deepseek-flash` dan `deepseek-v4-pro`. Pilih model melalui `agents.model_id` yang merujuk katalog `llm_models`; Pro tersedia sebagai **DeepSeek V4 Pro (Reasoning)**. Mengganti model agent perlu menaikkan `config_version` dan menghapus cache konfigurasi melalui alur update agent.

DeepSeek mengaktifkan thinking secara default, tetapi batas lama worker sebesar 1.024 token juga membatasi ruang reasoning. Factory kini menambahkan 8.192 token ke anggaran pemanggil: worker WhatsApp memiliki batas gabungan reasoning dan JSON sebesar 9.216 token. Ini satu batas gabungan, bukan jaminan pembagian token; keluaran yang terpotong tetap dianggap gagal dan mengikuti retry job. Timeout tiap panggilan tetap 120 detik. Respons WhatsApp tetap dibatasi 4.096 karakter.

Parser hanya memakai JSON jawaban akhir untuk keputusan `reply`, `transfer`, atau `skip`; `reasoning_content` tidak dikirim ke pelanggan atau disimpan sebagai chat. JSON mode dipertahankan agar reasoning tidak membutuhkan tool call tambahan. Pro dan reasoning yang lebih panjang dapat menambah biaya dan waktu respons. Uji dengan percakapan sintetis tanpa memanggil Meta sebelum mengganti model agent aktif.

Parameter mengikuti [Thinking Mode](https://api-docs.deepseek.com/guides/thinking_mode/) dan [Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/) DeepSeek, diperiksa 16 Desember 2026. Kode worker perlu dideploy sebelum model agent aktif dipindahkan ke Pro agar anggaran token baru dipakai.

## Pelanggan baru

Saat sebuah nomor pertama kali chat, mode percakapannya ditentukan sekali dari `tenants.new_chat_mode`:

| `new_chat_mode` | Ada agent aktif | Mode awal |
|---|---|---|
| `ai` | ya | `ai`, agent langsung membalas |
| `ai` | tidak | `human` |
| `human` | ya atau tidak | `human`, staf membalas |

Nilai awal tenant baru `human`. Kolom ini diubah dari halaman AI Agents atau [`POST /api/v1/tenants/update`](../api/tenant.md), berlaku tanpa restart, dan tidak mengubah percakapan lama. Pada tenant `human`, agent dapat diuji dengan mengubah mode satu percakapan menjadi `ai`; chat masuk berikutnya mempertahankan mode itu.

Setelah percakapan dibuat, mode berubah menjadi `human` saat staf membalas dari WhatsApp Business atau agent memilih `transfer`, dan menjadi `ai` hanya lewat perubahan manual. Setiap transfer diawali chat ke pelanggan, minimal kalimat bahwa percakapan dialihkan ke staf lain. Agent aktif, status tenant, kontak internal, jendela layanan WhatsApp, dan guard job tetap diperiksa sebelum setiap balasan.

Tes database memakai `INCREDIUM_TEST_DATABASE_URL` menuju database localhost sementara yang sudah dipasang dari DDL referensi, dengan ekstensi `pg_trgm`, fungsi `nanoid()`, dan role Supabase yang diperlukan. Semua data sintetis dibatalkan melalui rollback; tes menolak hostname nonlokal dan dilewati bila variabel belum diisi. Jalankan bersama suite melalui `uv run python -m unittest discover -s tests`. Tes tidak memanggil Meta, provider LLM, atau API pipeline eksternal.

## Pipeline Ailene

Isi `AILENE_API_BASE_URL` dengan origin backend Go `ailene-os-apis`, tanpa `/api/v2`, dan `AILENE_API_CLIENT_SECRET` dengan `CLIENT_SECRET` backend tersebut. Deploy perubahan Go sebelum Python. Keduanya opsional; tanpa pasangan konfigurasi ini, worker tetap membalas tanpa integrasi pipeline. Hanya tenant dengan slug tepat `ailene` yang memanggil integrasi ini. Konfigurasi ini tidak mengaktifkan agent tenant.

Sebelum memanggil LLM, worker membaca `POST /api/v2/whatsapp/automation/pipeline` dengan `conv_id` dari job. Conversation tanpa link menghasilkan konteks kosong dan tidak membuat pipeline atau link baru. Katalog dari Go menentukan `allowed_stages`; field keputusan opsional `pipeline_stage` dan `pipeline_reason` memilih kemajuan berdasarkan bukti pelanggan, termasuk saat action `transfer` atau `skip`.

Worker memeriksa tenant aktif, agent/versi, mode AI, status internal, dan generasi job di bawah kunci database sebelum memanggil `POST /api/v2/whatsapp/automation/update-stage`. ID conversation, pipeline, chat pemicu, dan versi konteks berasal dari server, bukan keluaran LLM. API Go memeriksa ulang link, versi pipeline, dan katalog dalam transaksi. Hanya kemajuan stage SDR nonterminal yang diizinkan; `meeting_booked`, BDR, hasil terminal, dan perpindahan mundur tetap ditangani staf. Tidak ada sinkronisasi ke `wa_leads.stage_id` karena katalog pipeline OS berbeda dari stage inbox Incredium.

Riwayat pipeline mencatat alasan dengan penanda `WhatsApp AI`, ID conversation, dan ID chat pemicu. Kolom `changed_by` memakai pengguna pembuat link; penanda riwayat menjelaskan bahwa perubahan dijalankan automation. Satu chat pemicu hanya boleh menghasilkan satu perubahan pada pipeline yang sama; pengulangannya diterima tanpa menulis ulang riwayat. Untuk chat baru, versi konteks lama menghasilkan `409`, lalu worker melanjutkan aksi percakapan tanpa menimpa keputusan staf. Kegagalan jaringan/API lainnya memakai retry job yang sudah ada sebelum pesan WhatsApp dikirim; setelah lima percobaan gagal, job berstatus `failed`. Tidak ada migrasi database untuk integrasi ini.
