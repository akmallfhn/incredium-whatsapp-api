# Agents

Agent automation Incredium berjalan di pekerja terpisah dari respons webhook Meta. Database menyimpan pekerjaan dan hasilnya agar proses dapat dilanjutkan setelah restart.

| Agent | Pemicu | Yang diubah |
|---|---|---|
| Balasan WhatsApp | Chat inbound baru, setelah debounce dua detik | `agent_reply_jobs`, `wa_leads.mode`, `wa_chats` outbound |

SDR Ailene mengirim pesan pembuka dari WhatsApp Business. Echo untuk draf pembuka Ailene yang sama dengan `AILENE_SDR_OPENING_MESSAGE` mempertahankan mode percakapan sehingga lead baru pada mode AI bisa dibalas setelah pesan inbound. Untuk echo staff lainnya, perilaku alih kendali ke mode human tetap berlaku.

Prompt, personality, kondisi transfer, sumber konteks, dan batas operasi Ailene tersedia di [konfigurasi Ailene](ailene/README.md). Pemasangan konfigurasi tidak otomatis mengaktifkan agent.

## Aturan bersama

- Provider berasal dari `llm_provider`, ID model dari `llm_models`, dan API key tetap dari environment. Katalog dikelola modul `app/modules/llm/`; `app/modules/agents/llm.py` adalah factory bersama.
- Panggilan LLM tidak berjalan sebelum webhook menjawab Meta dan tidak memakai session transaksi webhook.
- Kegagalan node LangGraph dicatat di state atau status job tanpa membatalkan penyimpanan chat.
- Token keluaran dibatasi di kode dan perlu dievaluasi terhadap jawaban WhatsApp terpanjang yang realistis.
- Pemeriksaan akhir dan guard tulis berada di SQL agar konfigurasi, mode, atau generasi job yang berubah tidak menghasilkan balasan usang.
- Semua repository, service, dan pekerja dirakit di [app/server.py](../../app/server.py).
