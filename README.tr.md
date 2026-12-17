# Antigravity Panel

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platform: Windows](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D4?logo=windows&logoColor=white)](#gereksinimler)
[![Bağımlılık: Sıfır](https://img.shields.io/badge/Ba%C4%9F%C4%B1ml%C4%B1l%C4%B1k-S%C4%B1f%C4%B1r%20(Sadece%20Stdlib)-10B981)](#mimari)
[![Gizlilik: Sadece Localhost](https://img.shields.io/badge/A%C4%9F-Yaln%C4%B1zca%20127.0.0.1-4F7CFF)](#gizlilik-ve-güvenlik-mimarisi)
[![Lisans: MIT](https://img.shields.io/badge/Lisans-MIT-F59E0B)](LICENSE)

> **Dil:** [English (README.md)](README.md) | **Türkçe**

**Antigravity Panel**, **Google Antigravity** için çoklu hesap geçişi ve canlı **5 saatlik / haftalık kota takibi** sunan, **sıfır dış bağımlılıklı Python 3.11 Windows sistem tepsisi yöneticisidir**.

Çalışma verilerinizi (sohbetler, projeler, eklentiler veya IDE durumu) taşımadan, kopyalamadan veya bozmadan Google Antigravity hesaplarınız arasında saniyeler içinde geçiş yapın. Panel düşük RAM tüketimiyle Windows sistem tepsisinde arka planda çalışır ve dahili **EN / TR** dil destekli yerel kontrol arayüzü (`http://127.0.0.1:8765`) sunar.

---

## Öne Çıkan Özellikler

- **Yalnızca Oturum Değiştiren Hesap Geçişi**: Çalışma dosyalarınız yerinde kalır; yalnızca Windows Credential Manager içindeki birleşik oturum kaydı (`gemini:antigravity-unified`), kullanıcıya özel **Windows DPAPI şifreli kasa** ile değiştirilir.
- **Canlı 5 Saatlik & Haftalık Kota Takibi**: Antigravity'nin `127.0.0.1` üzerindeki yerel `language_server` servisinden model bazlı 5 saatlik kotaları ve marka bazlı haftalık limitleri (**Gemini** ve **Claude & GPT**) **yalnızca siz Yenile'ye bastığınızda** okur.
- **Akıllı Hesap Önerisi**: Kalan kota ve yenilenme sürelerine göre Gemini ve Claude için sıradaki en hazır hesabı öne çıkarır.
- **Nazik Kapatma & Güvenli Geçiş**: Canlı kota snapshot'ı alır → Antigravity'yi `/F` zorlaması olmadan nazikçe kapatır → süreçlerin kapanmasını 15 sn'ye kadar bekler → kilit altında (`_SWITCH_LOCK`) oturumu değiştirir → Antigravity'yi yeniden başlatır. Zaman aşımında geçişi güvenle iptal eder.
- **Yerel Windows Sistem Tepsisi**: Saf `ctypes` (`Shell_NotifyIconW`) ile geliştirilmiştir; tek örnek (mutex) koruması, tepsi menüsünden hızlı hesap geçişi ve isteğe bağlı Windows başlangıcında otomatik başlatma (`HKCU\...\Run`) içerir.
- **Kart / Kompakt Görünüm & Bildirimler**: Detaylı kart görünümü ile kompakt tablo görünümü arasında geçiş yapın; 5 saatlik veya haftalık geri sayım sıfırlandığında isteğe bağlı masaüstü bildirimi alın.
- **Sıfır Bağımlılık & Sıfır CDN**: Yalnızca Python 3.11 standart kütüphanesi + tek dosyalık, harici CDN içermeyen arayüz (`EN / TR` geçişli).

---

## Gizlilik ve Güvenlik Mimarisi

Antigravity Panel tamamen yerel ve gizlilik odaklı olacak şekilde tasarlanmıştır:

| Güvenlik Katmanı | Uygulama |
| --- | --- |
| **Ağ Yüzeyi** | Sunucu yalnızca `127.0.0.1:8765` adresinde dinler. Yerel ağa veya internete açılmaz. |
| **Telemetri & Polling** | **Telemetri, dış ağ isteği veya arka plan polling yoktur.** Canlı kota yalnızca **Yenile** butonuna bastığınızda (ve hesap geçişinden sonra tek seferlik) okunur. |
| **Oturum Kasası** | Her hesabın oturumu **Windows DPAPI** (`CryptProtectData` + özel entropy) ile şifrelenerek `%LOCALAPPDATA%\AntigravityProfiles\_auth_vault\<sha256-email>.dpapi` altında saklanır. Yalnızca aynı makinedeki aynı Windows kullanıcısı çözebilir. |
| **Sır Hijyeni** | CSRF token, OAuth token ve credential blob'ları asla loglanmaz, düz metin olarak yazılmaz veya arayüze aktarılmaz. E-postalar loglarda maskelenir. |
| **Eşzamanlılık Koruması** | Hesap geçişi ve ilk yedekleme sırasında `_SWITCH_LOCK` alınır ve işlem bitene kadar sistem tepsisinden çıkış engellenir. |

Detaylar ve güvenlik açığı bildirimi için [SECURITY.md](SECURITY.md) dosyasına bakın.

---

## Gereksinimler

- **İşletim Sistemi**: Windows 10 veya Windows 11
- **Python**: Python 3.11 veya üzeri (standart Windows kurulumuyla gelen `pythonw.exe` dahil)
- **Uygulama**: Kurulu Google Antigravity Desktop

Herhangi bir `pip install` veya sanal ortam gerekmez.

---

## Hızlı Başlangıç

1. **Repoyu klonlayın veya indirin**:
   ```powershell
   git clone https://github.com/KynTr4/antigravity-panel.git
   cd antigravity-panel
   ```

2. **Paneli başlatın**:
   - **`start.bat`** dosyasına çift tıklayın veya PowerShell'den çalıştırın:
     ```powershell
     pythonw server.py --tray --open
     ```
   - Panel **Windows sistem tepsisinde** sessizce başlar ve tarayıcınızda `http://127.0.0.1:8765` adresini açar.
   - `config.json` ilk çalıştırmada otomatik oluşturulur (örnek şema için [config.example.json](config.example.json)).

3. **Hesap ekleyin ve geçiş yapın**:
   - Aktif hesabın canlı kotasını okumak ve oturumunu DPAPI kasasına kaydetmek için **Yenile**'ye tıklayın.
   - **+ Yeni Profil** ile ikinci hesabınızı ekleyin, ardından **Geç & Aç** (Antigravity açıksa **Snapshot Al, Kapat & Geç**) ile diğer Google hesabınıza giriş yapın.
   - Oturumlar kasaya kaydedildikten sonra çalışma dosyalarınız taşınmadan hesaplar arasında hızla geçiş yapabilirsiniz.

4. **İsteğe bağlı: PC açılışında otomatik başlatma**:
   - Arayüzdeki **Ayarlar** penceresinden (veya tepsi simgesine sağ tıklayarak) **PC açıldığında paneli sistem tepsisinde otomatik başlat** seçeneğini açın.

---

## Mimari

```text
antigravity-panel/
├── server.py               # Yerel HTTP API (127.0.0.1:8765), DPAPI kasası, güvenli geçiş, yerel kota okuyucu
├── tray.py                 # Yerel Win32 sistem tepsisi (ctypes Shell_NotifyIconW), tek örnek mutex, autostart
├── start.bat               # Tek tıkla başlatıcı (pythonw server.py --tray --open)
├── public/
│   └── index.html          # Tek dosya, sıfır CDN, dahili EN / TR destekli arayüz
├── assets/
│   └── panel.ico           # Sistem tepsisi ve pencere simgesi
├── config.example.json     # Örnek yapılandırma (yerel config.json .gitignore içindedir)
└── tests/                  # Mock tabanlı unittest paketi (hesap geçişi, nazik kapatma, tepsi, kilit, haftalık limit)
```

### Testleri Çalıştırma

Tüm testler mock kullanır; gerçek kimlik bilgilerinize veya çalışan Antigravity süreçlerine dokunmaz:

```powershell
python -m py_compile server.py tray.py
python -m unittest discover -s tests
```

---

## Sık Sorulan Sorular (SSS)

**Hesap değiştirince sohbetlerim ve projelerim taşınır veya silinir mi?**
Hayır. Antigravity Panel yalnızca Windows Credential Manager içindeki oturum kaydını (`gemini:antigravity-unified`) değiştirir. `%APPDATA%\Antigravity` ve `%USERPROFILE%\.gemini\antigravity` klasörleriniz olduğu yerde kalır.

**Neden "Antigravity kapalı — son snapshot gösteriliyor" yazıyor?**
Panel dış ağa bağlanmaz; canlı kota yalnızca Antigravity açıkken yerel `language_server` üzerinden okunabilir. Uygulama kapalıyken son kayıtlı snapshot gösterilir ve 5 saatlik geri sayım dolduğunda tahmini olarak yenilendiği belirtilir.

**Arayüz dilini nasıl değiştirebilirim?**
Tarayıcı diliniz otomatik algılanır; sağ üstteki **EN / TR** butonundan dilediğiniz zaman İngilizce ve Türkçe arasında geçiş yapabilirsiniz.

**Paneli tamamen nasıl kapatırım?**
Windows sistem tepsisindeki **Antigravity Panel** simgesine sağ tıklayıp **Çıkış** seçeneğine tıklayın.

---

## Sorumluluk Reddi (Disclaimer)

Antigravity Panel, kişisel iş akışını kolaylaştırmak için geliştirilmiş **bağımsız ve açık kaynaklı bir yerel araçtır**. **Google LLC veya Google Antigravity ekibi ile herhangi bir resmi bağı, ortaklığı veya onayı yoktur.** Tüm ürün adları ve ticari markalar ilgili sahiplerine aittir.

---

## Lisans

[MIT Lisansı](LICENSE) ile lisanslanmıştır. Telif Hakkı (c) 2026 **KynTrLabs** (`KynTr4`).
