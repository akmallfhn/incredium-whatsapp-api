# Ingatan pelanggan (Honcho)

Honcho membaca chat WhatsApp dan menyusun profil, fakta, serta ringkasan per pelanggan. Supabase tetap sumber data utama; Honcho hanya menyimpan salinan teks chat dan hasil olahannya. Knowledge bisnis seperti layanan dan harga tetap di `agent_knowledge_sources`.

## Konfigurasi

| Variabel | Kegunaan |
|---|---|
| `HONCHO_BASE_URL` | Alamat API; default Honcho Cloud, ganti untuk self-host |
| `HONCHO_API_KEY` | Key dengan akses semua workspace; kosong berarti fitur mati |

Honcho dinyalakan per tenant lewat kolom `tenants.is_honcho_enabled` (default `false`), yang dapat diubah melalui [`POST /api/v1/tenants/update`](../api/tenant.md). Saat `true`, chat tenant dikirim ke Honcho dan balasan AI memakai ingatannya. Saat `false`, keduanya berhenti. Perubahan berlaku tanpa restart.

Menyalakannya tidak langsung mengirim semua chat. Sebuah percakapan baru dikirim ketika pelanggannya mengirim chat setelah Honcho dinyalakan, dan saat itu **seluruh riwayat percakapan tersebut** ikut terkirim ke pihak ketiga. Contoh: chat 1–3 terjadi saat mati, lalu chat 4 masuk saat menyala, maka chat 1–4 dikirim. Percakapan yang diam tidak dikirim. Jangan menyalakannya untuk tenant yang menyimpan data pasien.

Waktu mulainya tersimpan di `tenants.honcho_enabled_at` dan diisi trigger database, sehingga perubahan langsung dari Supabase juga tercatat. Mematikan lalu menyalakan lagi memulai waktu baru; percakapan lama melanjutkan dari chat yang belum terkirim setelah ada chat masuk berikutnya.

## Pemetaan

| Honcho | Incredium |
|---|---|
| Workspace | `tenants.id`, jadi ingatan antar-tenant terpisah |
| Session | `wa_conversations.id` |
| Peer pelanggan | `pelanggan-<id percakapan tertua untuk nomor itu di tenant yang sama>` |
| Peer staf dan AI | `tim` dan `asisten-ai`; pesannya disimpan sebagai konteks tanpa dibuatkan profil |

Nama pelanggan dikirim sebagai metadata session. Nomor telepon tidak dikirim sebagai identitas, tetapi tetap terkirim bila tertulis di isi chat.

## Pengiriman chat

`MemorySyncWorker` memeriksa database setiap 15 detik untuk percakapan yang memenuhi syarat di atas dan memiliki chat teks yang belum tercatat di `memory_sync_chats`, lalu mengirim paling banyak 100 chat dari satu percakapan per putaran. Riwayat lama dan chat baru memakai jalur yang sama, sehingga tidak ada skrip impor terpisah dan jalur webhook tidak berubah. Kontak internal, lampiran, dan pesan kosong dilewati.

Percakapan yang sedang dikirim atau menunggu percobaan ulang tidak diklaim lagi supaya urutan chat terjaga. Gangguan jaringan, kredit habis, dan key yang ditolak dicoba terus dengan jeda sampai satu jam. Isi yang ditolak (`400`, `413`, `422`) berstatus `failed` setelah lima percobaan. Percobaan ulang memeriksa `chat_id` di metadata Honcho lebih dulu karena Honcho tidak menolak pesan ganda.

Honcho mengumpulkan pesan pendek sebelum mengolahnya, jadi fakta dari percakapan singkat baru muncul beberapa menit setelah dikirim. Riwayat 30 pesan terakhir di prompt menutup jeda ini.

## Pemakaian di balasan

`CustomerMemory.recall` membaca profil, ringkasan, dan fakta yang relevan dengan batas waktu lima detik dan 4.000 karakter. Bila Honcho gagal, lambat, atau belum mengenal pelanggan, agent membalas seperti tanpa ingatan. Ingatan masuk ke prompt sebagai data yang bisa keliru; pesan terbaru dan knowledge selalu diutamakan, dan ingatan tidak dipakai sebagai bukti perubahan pipeline.

## Menghapus data

Mengubah `is_honcho_enabled` ke `false` atau menandai kontak sebagai internal menghentikan pengiriman, tetapi tidak menghapus yang sudah tersimpan. Hapus session atau workspace-nya melalui dashboard atau API Honcho; penghapusan bersifat permanen.
