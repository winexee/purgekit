# ClearBox

Hızlı, güvenli ve modern Linux sistem temizleme uygulaması (MVP).  
BleachBit'in güvenli ve sade alternatifi; Wise Disk Cleaner anlaşılırlığında tek pencereli GTK 4 / Libadwaita deneyimi.

## Mimari

- **Tek Uygulama (Normal + Yönetici Bir Arada):** Arayüz her zaman normal kullanıcıyla açılır (`root` olarak çalışmayı reddeder). Menüde yalnızca tek bir `.desktop` girişi bulunur.
- **`crates/clearbox-core`:** Sıfır dış bağımlılıklı (yalnızca Rust `std`) çekirdek kütüphane ve `clearbox-cli`:
  - Sembolik link (symlink) takibi kapalı (`symlink_metadata`), `..` yol taşması (path traversal) ve kritik sistem dizinlerine karşı korumalı dosya motoru (`fs_guard`).
  - `/proc` üzerinden açık tarayıcı/uygulama algılama (`proc_check`) ile veri bozulmasını önleme.
  - Güvenli "Tara (dry-run)" ve kullanıcı onaylı temizlik akışı.
- **`crates/clearbox-helper`:** Yalnızca kilitli sistem öğeleri seçilip "Temizle"ye basıldığında `pkexec` ile tek şifre sorarak çalışan minimal, **fail-closed** yardımcı ikili. Dışarıdan dosya yolu kabul etmez; yalnızca sabit allowlist sistem öğelerini işler.
- **`gui/`:** GTK 4.8.3 / Libadwaita 1.2.2 uyumlu (Ubuntu 24.04+, Debian 12/13, Pardus 23) Python (PyGObject) arayüzü. Açık/koyu tema ve TR/EN dil desteği.
- **`data/`:** Polkit policy (`tr.clearbox.ClearBox.policy`) ve tek `.desktop` girişi (`tr.clearbox.ClearBox.desktop`).

## Geliştirme ve Test

```bash
# 1. Rust çekirdek ve yardımcı ikiliyi derle + test et
cargo test
cargo build --release

# 2. Python GTK4 arayüzünü doğrula
python3 -m py_compile gui/clearbox_gui.py gui/clearbox_app/*.py

# 3. Normal kullanıcı olarak arayüzü başlat
python3 gui/clearbox_gui.py
```
