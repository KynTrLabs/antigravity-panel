# Antigravity Panel — Proje Kuralları

Bu dosya, bu projede çalışan tüm ajanlar için kalıcı proje hafızasıdır.
OpenCode bu dosyayı her oturumda otomatik okur. Kullanıcıya her zaman
**Türkçe, kısa ve net** cevap ver.

## Amaç

Antigravity hesapları arasında geçiş yaparken çalışma verilerini taşımadan
yalnızca oturum kimliğini değiştirmek. Panel sistem tepsisinde düşük RAM ile
arka planda çalışır ve PC açılışında otomatik başlar.

## Mimari (teknik sınırlar)

- **Python 3.11, yalnızca standart kütüphane** — harici bağımlılık ekleme.
- Panel sunucusu yalnızca `127.0.0.1:8765` üzerinde dinler.
- Frontend: `public/index.html` (tek dosya, harici CDN yok).
- Tray: `tray.py` — ctypes `Shell_NotifyIconW`, gizli Win32 penceresi, tek örnek
  mutex (`Local\AntigravityPanelTray_v1`), `pythonw.exe server.py --tray`.
- Otomatik başlatma: `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`
  altında `AntigravityPanel` değeri.
- Hesap oturumu tek global Credential Manager kaydında
  (`gemini:antigravity-unified`) tutulur; çalışma verileri
  `%APPDATA%\Antigravity` ve `%USERPROFILE%\.gemini\antigravity` altında ortak
  kalır. Her hesabın oturumu `%LOCALAPPDATA%\AntigravityProfiles\_auth_vault\
  <sha256email>.dpapi` altında DPAPI ile saklanır.

## Yerel language_server iletişimi

Panelin normal çalışma akışı yalnızca `server.py` içinde tanımlı sabit
yollarla çağrı yapar:

- `LANGUAGE_SERVER_GET_USER_STATUS` =
  `/exa.language_server_pb.LanguageServerService/GetUserStatus`
  → model bazlı 5 saatlik kotalar (`clientModelConfigs[].quotaInfo`).
- `LANGUAGE_SERVER_QUOTA_SUMMARY` =
  `/exa.language_server_pb.LanguageServerService/RetrieveUserQuotaSummary`
  → grup bazlı haftalık ve 5 saatlik kota özeti (`groups[].buckets[]`,
  `window`: `weekly` / `5h`).

Bu iki uç nokta `fetch_live_quota()` içinde kullanılır. Haftalık limitler
`RetrieveUserQuotaSummary` yanıtından marka bazında (`gemini`, `claude`)
çıkarılır; `GetUserStatus` yalnızca 5 saatlik veriyi verir.

Yeni bir yerel veri kaynağı/alan keşfi gerekiyorsa bu keşif kullanıcının açık
talebiyle `local-service-discovery` skill'i kullanılarak yapılır (hedef
uygulamanın kendi dosyalarında salt-okunur inceleme ve `127.0.0.1` üzerinde
salt-okunur deneme; sırları yazdırma, durum değiştirme, dış ağa çıkma).
Keşfedilen yol `server.py` içinde sabit olarak tanımlanıp mock testlerle
doğrulandıktan sonra normal akışın parçası olur.

## Kota ve güvenlik kuralları

- Canlı kota **yalnızca kullanıcı Yenile'ye bastığında** (`POST /api/refresh`)
  okunur. Periyodik polling, arka plan wakeup veya dış ağ isteği yoktur.
  Kullanıcının açık talebiyle yapılan salt-okunur keşif/teşhis denemeleri bu
  kuralın dışındadır.
- CSRF token, access/refresh/id token, credential blob ve benzeri sırlar asla
  loglanmaz, dosyaya yazılmaz, kullanıcıya gösterilmez.
- E-postalar kullanıcı yanıtlarında ve loglarda maskelenir (`ex***@gmail.com`).
- Proto3 JSON'da `remainingFraction` eksikse ve `resetTime` varsa kota tüketilmiş
  sayılır → `%0`.
- Snapshot içindeki `weekly_limits`:
  `{ "gemini"|"claude": { "percent": float, "reset_at": iso|null, "source": "live" } }`.
  Profildeki `weekly_limits` ayrıca `synced_at` alanı taşır.
- `apply_live_snapshot()` snapshot'ı yalnızca hesap eşleşiyorsa aktif profile
  yazar; farklı hesabın snapshot'ı kendi hesabı altında önbelleğe alınır.

## Güvenli hesap geçişi (bozulmamalı)

Akış: kullanıcı onayı → snapshot → `/F` olmadan nazik kapatma → 15 sn / 500 ms
bekleme → credential-only swap (`_SWITCH_LOCK`) → Antigravity'yi başlatma.
Zaman aşımında swap **yapılmaz**. Çalışmalar taşınmaz, yerinde kalır.

Gerçek hesap geçişi kullanıcı onayı olmadan çalıştırılmaz; testler yalnızca
mock/unit düzeyinde olur. Hesap geçişi veya yedekleme sürerken tepsi `Çıkış`
engellenir. Test amaçlı gerçek credential okuma/yazma yapılmaz.

## Geliştirme ve doğrulama

- Testler: `python -m unittest discover -s tests`
- Sözdizimi: `python -m py_compile server.py tray.py`
- Frontend JS değişikliğinde script bloğunun sözdizimini kontrol et.
- Paneli yeniden başlatmak için önce tepsi penceresine `WM_CLOSE` gönder
  (`tray.WINDOW_CLASS`), port 8765'in boşalmasını bekle, sonra
  `pythonw.exe server.py --tray` başlat. Eski `server.py` süreçlerini bırakma.
- Mevcut davranışı bozmadan küçük ve hedefli değişiklik yap; yeni davranış için
  mock/unit test ekle.
- Kullanıcının yerel `config.json` dosyasını habersiz değiştirme veya repoya commit etme.
