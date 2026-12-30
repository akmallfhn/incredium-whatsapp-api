# Konfigurasi asisten AI Ailene B2C

Paket ini untuk tenant slug tepat `ailene-b2c`. Isinya CS perorangan di ailene.id, terpisah dari SDR Ailene for Business di slug `ailene`. File dipetakan ke `agents.personality`, `agents.system_prompt`, `agents.transfer_conditions`, dan satu sumber teks aktif di `agent_knowledge_sources`. Nama agent: **Asisten Ailene**. Model: katalog DeepSeek **DeepSeek V4 Pro (Reasoning)** (`model_id=5`, `api_model=deepseek-v4-pro`). API key tetap di environment backend.

Runtime memakai [knowledge.md](knowledge.md), yaitu knowledge CS lengkap plus FAQ bantuan, pindah, syarat, privasi, dan vibe coding publik. [knowledge-full.md](knowledge-full.md) menyimpan salinan sumber 30 Desember 2026. Worker mengirim paling banyak 64.000 karakter knowledge gabungan, termasuk judul. Knowledge runtime B2C beserta judul berukuran 28.784 karakter.

Saat memasang, kunci baris tenant, periksa model DeepSeek, tulis agent dan knowledge dalam satu transaksi, lalu invalidasi `agent:tenant:<tenant_id>`. Jangan mengubah `tenants.active_agent_id` tanpa instruksi aktivasi. Jangan mengubah tenant slug `ailene`. Batas 64.000 karakter baru aktif setelah kode worker di-deploy.

## Tujuan CS

Menjawab calon pembeli dan member: kelas, paket terkecil yang cukup, cara beli, dan akses. Kebutuhan perusahaan diarahkan ke biz.ailene.id lalu dialihkan ke staf. Ini bukan alur quick call 15 menit.

## Batas runtime

`tenants.new_chat_mode` tenant ini bernilai `human` sampai diubah manual. Conversation baru ditangani staf. Pipeline Go hanya jalan untuk slug `ailene`, jadi B2C selalu `pipeline_stage` null.

FASE A berlaku sampai 31 Desember 2026 23.59 WIB. FASE B hanya dipakai setelah tim mengonfirmasi rilis live dan knowledge di-update. Setelah 1 Januari 2027, hapus bagian FASE A dari knowledge runtime dan knowledge lengkap.

## Pemasangan 30 Desember 2026

Agent **Asisten Ailene** sudah dibuat di tenant `ailene-b2c` dengan model DeepSeek V4 Pro (Reasoning), personality, prompt, kondisi transfer, dan knowledge aktif. `tenants.active_agent_id` tetap null dan `new_chat_mode` tetap `human`. Tenant slug `ailene` tidak diubah.

Lima skenario sintetis melalui graph dan DeepSeek V4 Pro lulus tanpa memanggil Meta: harga KelasClaude, gaptek, akses belum muncul setelah 20 menit, training perusahaan, dan permintaan manusia. Aktivasi dan penggantian mode chat baru tetap menunggu instruksi.

## Knowledge lengkap 30 Desember 2026

Batas worker dinaikkan dari 6.000 ke 64.000 karakter agar FAQ CS tidak terpotong. Knowledge runtime B2C diganti ke versi lengkap, lalu ditambah syarat, privasi, dan FAQ bantuan publik. Prompt dan kondisi transfer ikut diperbarui supaya pertanyaan detail yang jawabannya ada di knowledge tidak langsung dialihkan.

Enam skenario sintetis tambahan lulus tanpa memanggil Meta: belajar dari HP, progres beda perangkat, jadwal bootcamp JagoHermes Januari, syarat sertifikat, Zen mode, dan email konfirmasi tidak masuk.
