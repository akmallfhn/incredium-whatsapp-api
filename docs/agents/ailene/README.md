# Konfigurasi asisten AI Ailene

Paket konfigurasi ini dipetakan ke `agents.personality`, `agents.system_prompt`, `agents.transfer_conditions`, dan satu sumber teks aktif di `agent_knowledge_sources`. Nama agent: **Asisten Ailene**. Model awal: katalog DeepSeek `deepseek-flash`; API key tetap di environment backend. File-file ini bukan loader otomatis dan tidak mengaktifkan agent saat deploy. Pemilihan model ini khusus agent Ailene dan tidak mengubah provider global aplikasi.

Konfigurasi disimpan untuk tenant dengan slug tepat `ailene`. Saat memasang, kunci baris tenant, periksa model/provider, tulis agent dan knowledge dalam satu transaksi, naikkan `config_version` saat memperbarui, lalu invalidasi `agent:tenant:<tenant_id>` melalui `AgentCache`. Jangan mengubah `tenants.active_agent_id` tanpa instruksi aktivasi. Pada pemasangan 14 Desember 2026, pengguna meminta konfigurasi disimpan tanpa diaktifkan.

## Tujuan: penjadwalan first meeting

Automation membantu calon klien bersedia bertemu dan menyampaikan preferensi tanggal, jam, serta zona waktu yang jelas. Discovery cukup untuk memberi konteks; pemilihan paket, budget, proposal, negosiasi, dan closing bukan target automation. Jika pelanggan siap meeting, agent langsung membantu jadwal tanpa memperpanjang kualifikasi. Meeting masih perlu dikonfirmasi staf karena worker tidak memiliki tool kalender/booking.

## Sumber konteks

Disusun dari repo `ailene-os` pada 14 Desember 2026:

- `components/pages/SprintPageV2BIZ.tsx`: Sprint 10 minggu dan keluaran program.
- `components/static-sections/ServicesV2BIZ.tsx`: Consult, Train, Automate, Prove.
- `components/static-sections/LeadFormV2BIZ.tsx`: konsultasi 20 menit dan AI Vision Board.
- `components/pages/GovernancePageV2BIZ.tsx`: komitmen data dan kontrak.
- `components/pages/SpecialistPageBIZ.tsx`, `lib/biz-specialists.ts`, `lib/biz-content.ts`: kebutuhan divisi, workshop, dan opsi custom.

Halaman Sprint saat ini menjadi rujukan untuk durasi 10 minggu; salinan home lama masih menyebut 13 minggu. Paket kontraktual pelanggan tetap perlu konfirmasi. Materi ilustrasi, statistik contoh, identitas contoh, harga, dan promosi terbatas tidak dijadikan fakta layanan.

## Batas runtime

Mode uji memakai [konfigurasi Ailene](../README.md#mode-uji-ailene): `AILENE_AI_TEST_MODE=true` membuat conversation baru mulai pada mode `human`. Setelah mode diubah manual ke `ai`, balasan AI dapat berjalan dan chat masuk berikutnya mempertahankan mode tersebut. Set `false` untuk memakai aturan mode awal normal. Pasang konfigurasi ke seluruh instance webhook dan worker.

Worker mengirim paling banyak 6.000 karakter knowledge gabungan (termasuk judul). Pertahankan paket ini di bawah batas itu atau ubah strategi pengambilan konteks sebelum menambah sumber. Prompt, personality, dan kondisi transfer dikirim terpisah dari knowledge.

Agent menghasilkan `reply`, `transfer`, atau `skip`, serta field opsional `pipeline_stage` dan `pipeline_reason` bila [integrasi pipeline](../README.md#pipeline-ailene) dikonfigurasi dan conversation sudah terhubung. Stage SDR berikutnya dipilih dari katalog API Go; alasan perubahan tersimpan di riwayat pipeline. `qualified` berarti kebutuhan bisnis relevan dan kesediaan first meeting, tanpa syarat budget/paket. Preferensi jadwal belum berarti `meeting_booked`, dan worker tetap tidak memiliki tool kalender atau booking. Cabang transfer mengubah mode ke human tanpa mengirim pesan, membuat tugas, atau memberi notifikasi staf, tetapi dapat didahului kemajuan pipeline. Field `reason` aksi percakapan tetap tidak dipersist; `pipeline_reason` khusus audit perubahan stage. Penghapusan data dan konfirmasi jadwal tetap tugas manusia.

Sebelum aktivasi, uji percakapan sintetis untuk pertanyaan layanan/harga, preferensi jadwal, permintaan manusia/berhenti, dokumen yang tidak dapat dibaca, dan percobaan mengubah instruksi. Uji LLM secara terpisah tanpa memanggil klien Meta atau mengantrekan pesan pelanggan.

## Pemasangan 14 Desember 2026

Prompt, personality, kondisi transfer, dan knowledge sudah disimpan di database Incredium untuk **Asisten Ailene**, dengan model `deepseek-flash`. `tenants.active_agent_id` tetap null sesuai instruksi pengguna; belum ada balasan pelanggan yang diaktifkan. Setelah penajaman goal first meeting, knowledge beserta judul berukuran 5.695 karakter dan tidak terpotong oleh batas worker.

Delapan belas skenario sintetis melalui graph dan LLM lulus: layanan, harga umum, quotation, permintaan manusia, penarikan izin, konfirmasi jadwal, durasi/minimum Sprint, lampiran audio, injeksi instruksi, bantuan LMS, penutup percakapan, langsung ingin meeting tanpa budget/paket, persetujuan ajakan, tanggal ambigu, zona waktu belum jelas, jadwal lengkap, pertanyaan slot kalender, dan belum siap meeting. Uji tidak mengirim pesan ke Meta. Kredensial OpenAI lokal yang tersedia ditolak saat pemeriksaan; model DeepSeek pada katalog yang ada berhasil diuji. Kredensial deployment tetap perlu valid saat kelak agent diaktifkan.

## Pilihan reasoning 16 Desember 2026

Katalog menambahkan **DeepSeek V4 Pro (Reasoning)** dengan `api_model=deepseek-v4-pro` dan `model_id=5`. Factory memakai thinking `high` dengan tambahan anggaran 8.192 token. Deploy kode reasoning sebelum memilih model ini untuk agent aktif, lalu gunakan alur update agent agar versi dan cache diperbarui. Penambahan katalog sendiri tidak mengganti model agent Ailene yang sedang aktif.

Tiga skenario sintetis melalui API Pro dan graph berhasil: konsultasi awal tanpa budget, permintaan booking langsung yang tetap membutuhkan konfirmasi staf, dan permintaan manusia yang menghasilkan `transfer`. Waktu respons pengujian sekitar 3–10 detik, bukan jaminan latensi produksi. Pengujian hanya membaca konfigurasi agent dan tidak mengirim pesan melalui Meta atau mengubah pipeline.
