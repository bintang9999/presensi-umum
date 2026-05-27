import requests
from bs4 import BeautifulSoup
import time
import json
import os
import signal
import sys
import re
import random
import threading
import hashlib
import telebot
from telebot import types

# ==================== KONFIGURASI ====================
from dotenv import load_dotenv

# Gunakan absolute path berdasarkan lokasi file script ini
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

BOT_TOKEN = os.getenv("BOT_TOKEN")

if not BOT_TOKEN:
    print("❌ Error: BOT_TOKEN tidak ditemukan di file .env!")
    sys.exit(1)

DB_FILE = os.path.join(BASE_DIR, "users_db.json")
BASE_URL = "https://raising.almaata.ac.id"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "X-Requested-With": "XMLHttpRequest",
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Origin": BASE_URL
}

# ==================== DATABASE & THREAD SAFETY ====================
db_lock = threading.Lock()

def load_db():
    with db_lock:
        if os.path.exists(DB_FILE):
            try:
                with open(DB_FILE, "r") as f:
                    return json.load(f)
            except Exception:
                pass
        return {"users": {}}

def save_db(data):
    with db_lock:
        try:
            with open(DB_FILE, "w") as f:
                json.dump(data, f, indent=4)
        except Exception as e:
            print(f"❌ Error saving database: {e}")

# Cache Sesi & Namespace In-Memory
SESSIONS = {}   # {chat_id: requests.Session}
NAMESPACES = {} # {chat_id: namespace_string}

bot = telebot.TeleBot(BOT_TOKEN)
monitor_event = threading.Event()

# ==================== HELPER FUNCTIONS ====================

def get_md5(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()

def sync_session_and_namespace(session, f1, f2):
    """Melakukan login ke portal Alma Ata menggunakan F1 dan F2 hash MD5"""
    url_form = f"{BASE_URL}/welcome"
    url_post = f"{BASE_URL}/auth/login"

    try:
        # 1. Ambil halaman login untuk pemicu CSRF awal
        r_get = session.get(url_form, headers=HEADERS, timeout=30)
        if r_get.status_code != 200:
            return None, False

        soup = BeautifulSoup(r_get.text, "html.parser")
        
        csrf_input = soup.find("input", {"name": "csrf_test_name"})
        if csrf_input is None:
            token = session.cookies.get("csrf_cookie_name")
            if not token:
                return None, False
        else:
            token = csrf_input.get("value")

        # 2. Cari target POST form action jika dinamis
        login_form = soup.find("form")
        if login_form and login_form.get("action"):
            url_post = login_form.get("action")
            if not url_post.startswith("http"):
                url_post = f"{BASE_URL}/{url_post.lstrip('/')}"
                
        # 3. Kirim data login (menggunakan F1 dan F2 MD5)
        payload = {
            'csrf_test_name': token,
            'f1': f1,
            'f2': f2,
            'slogin': 'LOGIN'
        }
        r_post = session.post(url_post, data=payload, headers={"Referer": url_form, **HEADERS}, allow_redirects=True)
        
        # 4. Validasi login berhasil
        if session.cookies.get("ci_session") and "logout" in r_post.text.lower():
            match = re.search(r'almaata\.ac\.id/([a-f0-9]{32,40})/', r_post.url)
            if match:
                namespace = match.group(1)
                return namespace, True
        return None, False
    except Exception as e:
        print(f"❌ Error Login Auth: {e}")
        return None, False

def extract_id_mahasiswa(session, namespace):
    """Mengekstrak ID mahasiswa internal secara dinamis dari dashboard presensi"""
    try:
        url_dashboard = f"{BASE_URL}/{namespace}/dashboard/perkuliahan/presensi"
        r = session.get(url_dashboard, headers=HEADERS, timeout=30)
        if r.status_code != 200:
            return None
        
        # Gunakan BeautifulSoup untuk mencari tag input id_mahasiswa yang bernilai angka
        soup = BeautifulSoup(r.text, "html.parser")
        inputs = soup.find_all("input", {"name": "id_mahasiswa"})
        for inp in inputs:
            val = inp.get("value")
            if val and val.strip().isdigit():
                return val.strip()

        # Regex fallback jika BeautifulSoup tidak menemukan input di atas
        match = re.search(r'name="id_mahasiswa"\s+value="(\d+)"', r.text)
        if match:
            return match.group(1)

        match2 = re.search(r'id_mahasiswa\s*:\s*["\']?(\d+)', r.text)
        if match2:
            return match2.group(1)
            
        return None
    except Exception as e:
        print(f"❌ Error extracting ID Mahasiswa: {e}")
        return None

def send_telegram(chat_id, msg):
    try:
        bot.send_message(chat_id, msg, parse_mode="Markdown")
    except Exception as e:
        print(f"❌ Gagal mengirim pesan ke Chat ID {chat_id}: {e}")

def tembak_presensi(session, chat_id, id_mhs, namespace, idp, kode, matkul):
    """Mengirim presensi otomatis dengan token CSRF baru"""
    try:
        url_dashboard = f"{BASE_URL}/{namespace}/dashboard/perkuliahan/presensi"
        session.get(url_dashboard, headers=HEADERS, timeout=30)
        
        token_fresh = session.cookies.get("csrf_cookie_name")
        url_api = f"{BASE_URL}/{namespace}/api/perkuliahan/create_presensi_mahasiswa_by_kode/{idp}"
        
        payload = {
            "id_mahasiswa": id_mhs,
            "kode_presensi": kode,
            "csrf_test_name": token_fresh
        }
        
        local_headers = {**HEADERS, "Referer": url_dashboard}
        r = session.post(url_api, data=payload, headers=local_headers, timeout=30)
        
        if "json" in r.headers.get("Content-Type", ""):
            js = r.json()
            msg = js.get("message", "No Message")
            if js.get("status") or "berhasil" in msg.lower():
                send_telegram(chat_id, f"✅ *AUTO PRESENSI BERHASIL*\n📚 {matkul}\n🔑 Kode: `{kode}`")
                return True
            send_telegram(chat_id, f"⚠️ *DITOLAK SERVER*\n📚 {matkul}\n💬 {msg}")
        return False
    except Exception as e:
        send_telegram(chat_id, f"❌ *SYSTEM ERROR*\n{matkul}\n`{e}`")
        return False

# ==================== CORE BACKGROUND THREAD ====================

def monitoring_loop():
    global SESSIONS, NAMESPACES
    print("🚀 Background Monitoring Thread Aktif!")
    
    last_report_times = {} # {chat_id: timestamp}
    
    while True:
        try:
            db = load_db()
            users = db.get("users", {})
            
            # Ambil semua chat ID yang status monitoring-nya aktif
            active_users = [cid for cid, u in users.items() if u.get("is_monitoring", False)]
            
            if not active_users:
                print(f"⏳ [{time.strftime('%H:%M:%S')}] Tidak ada user aktif. Menunggu instruksi...")
                monitor_event.wait(timeout=120)
                monitor_event.clear()
                continue
                
            current_time = time.time()
            
            for chat_id_str in active_users:
                chat_id = int(chat_id_str)
                user_data = users[chat_id_str]
                f1 = user_data["f1"]
                f2 = user_data["f2"]
                id_mhs = user_data["id_mhs"]
                sudah_absen = set(user_data.get("sudah_absen", []))
                
                # Buat session baru jika belum ada di cache
                if chat_id not in SESSIONS:
                    SESSIONS[chat_id] = requests.Session()
                    
                session = SESSIONS[chat_id]
                namespace = NAMESPACES.get(chat_id)
                
                # Login jika namespace belum diperoleh
                if not namespace:
                    print(f"🔑 [{user_data['npm']}] Memulai sinkronisasi sesi...")
                    namespace, success = sync_session_and_namespace(session, f1, f2)
                    if not success:
                        print(f"❌ [{user_data['npm']}] Gagal login. Lewati.")
                        continue
                    NAMESPACES[chat_id] = namespace
                
                # Kirim laporan status berkala (setiap 2 jam) ke Telegram user
                last_rep = last_report_times.get(chat_id, 0)
                if current_time - last_rep >= 7200:
                    send_telegram(chat_id, "🛡️ *Laporan Berkala:* Sistem terus memantau presensi Anda secara otomatis.")
                    last_report_times[chat_id] = current_time
                
                # Ambil daftar pertemuan/presensi
                api_url = f"{BASE_URL}/{namespace}/api/datatable/perkuliahan/daftar_pertemuan_presensi_mahasiswa/{id_mhs}"
                try:
                    r = session.get(api_url, params={"length": 15}, headers=HEADERS, timeout=30)
                except Exception as e:
                    print(f"⚠️ [{user_data['npm']}] Timeout koneksi: {e}")
                    continue
                    
                if r.status_code != 200 or "json" not in r.headers.get("Content-Type", ""):
                    # Sesi expired, lakukan login ulang
                    print(f"🔄 [{user_data['npm']}] Sesi kedaluwarsa. Login ulang...")
                    namespace, success = sync_session_and_namespace(session, f1, f2)
                    if success:
                        NAMESPACES[chat_id] = namespace
                        # Ulangi request API
                        api_url = f"{BASE_URL}/{namespace}/api/datatable/perkuliahan/daftar_pertemuan_presensi_mahasiswa/{id_mhs}"
                        r = session.get(api_url, params={"length": 15}, headers=HEADERS, timeout=30)
                    else:
                        print(f"❌ [{user_data['npm']}] Gagal menyinkronkan ulang sesi.")
                        continue
                
                # Proses data kehadiran
                data = r.json().get("data", [])
                db_updated = False
                
                for m in data:
                    idp = str(m["id_pertemuan_presensi"])
                    matkul = m["nama_matakuliah"]
                    kode = m["kode"]
                    is_done = str(m.get("status_presensi", "0"))
                    
                    # Jika ada kode valid, belum diabsen di web, dan belum tercatat sukses di log bot
                    if kode and kode != "-" and is_done == "0" and idp not in sudah_absen:
                        print(f"🎯 [{user_data['npm']}] Menemukan kelas aktif: {matkul} (Kode: {kode}). Mengeksekusi...")
                        if tembak_presensi(session, chat_id, id_mhs, namespace, idp, kode, matkul):
                            sudah_absen.add(idp)
                            
                            # Update database
                            latest_db = load_db()
                            if chat_id_str in latest_db["users"]:
                                latest_db["users"][chat_id_str]["sudah_absen"] = list(sudah_absen)
                                save_db(latest_db)
                                db_updated = True
                
                if db_updated:
                    # Refresh dictionary lokal jika ada update
                    users = load_db().get("users", {})
                
                # Beri jeda 3 detik antar user untuk meminimalkan beban server
                time.sleep(3)
                
            sleep_time = random.randint(120, 180)
            print(f"⏳ [{time.strftime('%H:%M:%S')}] Batch check selesai. Standby {sleep_time}s...")
            monitor_event.wait(timeout=sleep_time)
            monitor_event.clear()
            
        except Exception as e:
            print(f"⚠️ Error di Monitoring Loop: {e}")
            monitor_event.wait(timeout=30)
            monitor_event.clear()

# ==================== TELEGRAM BOT INTERFACES ====================

def get_main_menu(chat_id, db):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    users = db.get("users", {})
    chat_id_str = str(chat_id)
    
    if chat_id_str not in users:
        btn_register = types.KeyboardButton("📝 Daftar / Login")
        markup.row(btn_register)
    else:
        is_mon = users[chat_id_str].get("is_monitoring", False)
        btn_toggle = types.KeyboardButton("🔴 Hentikan Pantau" if is_mon else "🟢 Mulai Pantau")
        btn_status = types.KeyboardButton("📊 Status Bot")
        btn_logout = types.KeyboardButton("❌ Logout / Hapus Akun")
        markup.row(btn_toggle, btn_status)
        markup.row(btn_logout)
    return markup

@bot.message_handler(commands=['start', 'menu'])
def send_welcome(message):
    db = load_db()
    chat_id_str = str(message.chat.id)
    
    if chat_id_str not in db["users"]:
        welcome_msg = (
            "👋 *Halo! Selamat datang di Bot Auto Presensi Alma Ata.*\n\n"
            "Silakan tekan tombol *📝 Daftar / Login* untuk menyinkronkan akun Anda."
        )
    else:
        user_data = db["users"][chat_id_str]
        npm = user_data.get("npm", "-")
        is_mon = user_data.get("is_monitoring", False)
        status_text = "🟢 Aktif (Memantau)" if is_mon else "🔴 Nonaktif (Pause)"
        welcome_msg = (
            "👋 *Halo kembali!*\n\n"
            f"• *Akun:* `{npm}`\n"
            f"• *Status Pemantauan:* *{status_text}*\n\n"
            "Gunakan tombol menu di bawah untuk mengontrol bot."
        )
    bot.send_message(message.chat.id, welcome_msg, parse_mode="Markdown", reply_markup=get_main_menu(message.chat.id, db))

# --- ALUR REGISTRASI (WIZARD) ---

@bot.message_handler(func=lambda msg: msg.text == "📝 Daftar / Login")
def handle_register_start(message):
    chat_id = message.chat.id
    msg = bot.send_message(
        chat_id,
        "📝 *Pendaftaran / Login Akun*\n\n"
        "Silakan ketik NIM/NPM Anda (contoh: `243200329`):\n\n"
        "_(Kirim /batal untuk membatalkan)_",
        parse_mode="Markdown",
        reply_markup=types.ReplyKeyboardRemove()
    )
    bot.register_next_step_handler(msg, process_npm_step)

def process_npm_step(message):
    chat_id = message.chat.id
    npm = message.text.strip()
    
    if npm.lower() == '/batal':
        db = load_db()
        bot.send_message(chat_id, "❌ Pendaftaran dibatalkan.", reply_markup=get_main_menu(chat_id, db))
        return
        
    if not npm.isdigit() or len(npm) < 5:
        msg = bot.reply_to(message, "⚠️ NIM/NPM harus berupa angka saja. Silakan masukkan kembali NIM/NPM Anda:")
        bot.register_next_step_handler(msg, process_npm_step)
        return

    msg = bot.send_message(
        chat_id,
        "🔑 *Masukkan Password Raising Anda*:\n",
        parse_mode="Markdown"
    )
    bot.register_next_step_handler(msg, process_password_step, npm)

def process_password_step(message, npm):
    chat_id = message.chat.id
    password = message.text.strip()
    
    if password.lower() == '/batal':
        db = load_db()
        bot.send_message(chat_id, "❌ Pendaftaran dibatalkan.", reply_markup=get_main_menu(chat_id, db))
        return

    status_msg = bot.send_message(chat_id, "🔄 Menghubungkan ke portal mahasiswa Alma Ata...")

    # Buat MD5 dari NIM & Password
    f1 = get_md5(npm)
    f2 = get_md5(password)
    
    # Inisialisasi session & coba login
    sess = requests.Session()
    namespace, success = sync_session_and_namespace(sess, f1, f2)
    
    if not success:
        db = load_db()
        bot.edit_message_text(
            chat_id=chat_id,
            message_id=status_msg.message_id,
            text="❌ *Login Gagal!*\nNIM/NPM atau Password Anda salah. Silakan tekan tombol Daftar kembali.",
            parse_mode="Markdown"
        )
        bot.send_message(chat_id, "Proses dibatalkan.", reply_markup=get_main_menu(chat_id, db))
        return
        
    # Ambil ID Mahasiswa otomatis
    bot.edit_message_text(
        chat_id=chat_id,
        message_id=status_msg.message_id,
        text="🔄 Sesi dikonfirmasi. Mengekstrak ID Mahasiswa internal...",
    )
    
    id_mhs = extract_id_mahasiswa(sess, namespace)
    
    if not id_mhs:
        bot.edit_message_text(
            chat_id=chat_id,
            message_id=status_msg.message_id,
            text="⚠️ Gagal mengekstrak ID Mahasiswa otomatis dari dashboard."
        )
        bot.send_message(
            chat_id,
            "Silakan masukkan ID Mahasiswa Anda secara manual (angka 5 digit, contoh: `10577`):\n"
            "_(Kirim /batal untuk membatalkan)_",
            parse_mode="Markdown"
        )
        bot.register_next_step_handler(message, process_id_mhs_fallback_step, npm, f1, f2, namespace, sess, status_msg.message_id)
        return
        
    # Sukses penuh! Simpan data
    db = load_db()
    chat_id_str = str(chat_id)
    
    old_sudah_absen = []
    if chat_id_str in db["users"]:
        old_sudah_absen = db["users"][chat_id_str].get("sudah_absen", [])
        
    db["users"][chat_id_str] = {
        "npm": npm,
        "f1": f1,
        "f2": f2,
        "id_mhs": id_mhs,
        "is_monitoring": True,
        "sudah_absen": old_sudah_absen
    }
    save_db(db)
    
    SESSIONS[chat_id] = sess
    NAMESPACES[chat_id] = namespace
    
    # Jalankan pemicu monitor jika tertidur
    monitor_event.set()
    
    bot.edit_message_text(
        chat_id=chat_id,
        message_id=status_msg.message_id,
        text=f"✅ *Koneksi Berhasil!*\n\n"
             f"• *NPM:* `{npm}`\n"
             f"• *ID Mahasiswa:* `{id_mhs}`\n"
             f"• *Namespace:* `{namespace[:8]}...`\n\n"
             f"Monitoring presensi otomatis Anda telah aktif!",
        parse_mode="Markdown"
    )
    bot.send_message(chat_id, "Selamat menggunakan!", reply_markup=get_main_menu(chat_id, db))

def process_id_mhs_fallback_step(message, npm, f1, f2, namespace, sess, status_msg_id):
    chat_id = message.chat.id
    id_mhs = message.text.strip()
    
    if id_mhs.lower() == '/batal':
        db = load_db()
        bot.send_message(chat_id, "❌ Pendaftaran dibatalkan.", reply_markup=get_main_menu(chat_id, db))
        return
        
    if not id_mhs.isdigit():
        msg = bot.reply_to(message, "⚠️ ID Mahasiswa harus berupa angka. Masukkan kembali:")
        bot.register_next_step_handler(msg, process_id_mhs_fallback_step, npm, f1, f2, namespace, sess, status_msg_id)
        return
        
    db = load_db()
    chat_id_str = str(chat_id)
    
    old_sudah_absen = []
    if chat_id_str in db["users"]:
        old_sudah_absen = db["users"][chat_id_str].get("sudah_absen", [])
        
    db["users"][chat_id_str] = {
        "npm": npm,
        "f1": f1,
        "f2": f2,
        "id_mhs": id_mhs,
        "is_monitoring": True,
        "sudah_absen": old_sudah_absen
    }
    save_db(db)
    
    SESSIONS[chat_id] = sess
    NAMESPACES[chat_id] = namespace
    monitor_event.set()
    
    bot.send_message(
        chat_id,
        f"✅ *Pendaftaran Berhasil!*\n\n"
        f"• *NPM:* `{npm}`\n"
        f"• *ID Mahasiswa (Manual):* `{id_mhs}`\n\n"
        f"Monitoring presensi otomatis telah aktif!",
        parse_mode="Markdown",
        reply_markup=get_main_menu(chat_id, db)
    )

# --- MENU HANDLERS ---

@bot.message_handler(func=lambda msg: msg.text == "🟢 Mulai Pantau")
def handle_start_monitoring(message):
    chat_id = message.chat.id
    chat_id_str = str(chat_id)
    db = load_db()
    
    if chat_id_str not in db["users"]:
        bot.reply_to(message, "❌ Anda belum terdaftar. Hubungkan akun dahulu.")
        return
        
    db["users"][chat_id_str]["is_monitoring"] = True
    save_db(db)
    
    # Bangunkan monitoring thread jika sedang tidur
    monitor_event.set()
    
    bot.send_message(
        chat_id,
        "🟢 *Pemantauan Diaktifkan!*\n"
        "Bot sekarang memantau presensi Anda secara otomatis di latar belakang.",
        parse_mode="Markdown",
        reply_markup=get_main_menu(chat_id, db)
    )

@bot.message_handler(func=lambda msg: msg.text == "🔴 Hentikan Pantau")
def handle_stop_monitoring(message):
    chat_id = message.chat.id
    chat_id_str = str(chat_id)
    db = load_db()
    
    if chat_id_str not in db["users"]:
        bot.reply_to(message, "❌ Anda belum terdaftar. Hubungkan akun dahulu.")
        return
        
    db["users"][chat_id_str]["is_monitoring"] = False
    save_db(db)
    
    bot.send_message(
        chat_id,
        "🔴 *Pemantauan Dinonaktifkan!*\n"
        "Bot berhenti memantau presensi Anda sampai diaktifkan kembali.",
        parse_mode="Markdown",
        reply_markup=get_main_menu(chat_id, db)
    )

@bot.message_handler(func=lambda msg: msg.text == "📊 Status Bot")
def handle_status(message):
    chat_id = message.chat.id
    chat_id_str = str(chat_id)
    db = load_db()
    
    if chat_id_str not in db["users"]:
        bot.reply_to(message, "❌ Anda belum terdaftar. Hubungkan akun dahulu.")
        return
        
    user_data = db["users"][chat_id_str]
    is_mon = user_data.get("is_monitoring", False)
    status_text = "🟢 Aktif (Memantau)" if is_mon else "🔴 Nonaktif (Pause)"
    
    has_session = "Terhubung ✅" if chat_id in SESSIONS else "Belum Login / Sesi Kedaluwarsa ❌"
    namespace = NAMESPACES.get(chat_id, "-")
    total_absen = len(user_data.get("sudah_absen", []))
    
    status_msg = (
        "📊 *STATUS BOT PRESENSI*\n\n"
        f"• *NIM/NPM:* `{user_data.get('npm', '-')}`\n"
        f"• *ID Mahasiswa:* `{user_data.get('id_mhs', '-')}`\n"
        f"• *Auto-Monitoring:* {status_text}\n"
        f"• *Koneksi Sesi:* {has_session}\n"
        f"• *Namespace:* `{namespace[:8] if namespace != '-' else '-'}`\n"
        f"• *Presensi Sukses:* `{total_absen}` kelas"
    )
    bot.send_message(chat_id, status_msg, parse_mode="Markdown", reply_markup=get_main_menu(chat_id, db))

@bot.message_handler(func=lambda msg: msg.text == "❌ Logout / Hapus Akun")
def handle_logout_confirm(message):
    chat_id = message.chat.id
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    btn_yes = types.KeyboardButton("✅ Ya, Hapus Akun Saya")
    btn_no = types.KeyboardButton("🔙 Batal")
    markup.row(btn_yes, btn_no)
    
    bot.send_message(
        chat_id,
        "⚠️ *Konfirmasi Penghapusan Akun*\n\n"
        "Apakah Anda yakin ingin menghapus akun Anda dari sistem bot? "
        "Semua kredensial dan riwayat presensi akan dihapus permanen.",
        parse_mode="Markdown",
        reply_markup=markup
    )

@bot.message_handler(func=lambda msg: msg.text == "✅ Ya, Hapus Akun Saya")
def handle_logout_execute(message):
    chat_id = message.chat.id
    chat_id_str = str(chat_id)
    db = load_db()
    
    if chat_id_str in db["users"]:
        del db["users"][chat_id_str]
        save_db(db)
        
    # Bersihkan cache in-memory
    SESSIONS.pop(chat_id, None)
    NAMESPACES.pop(chat_id, None)
    
    bot.send_message(
        chat_id,
        "🗑️ *Akun Anda berhasil dihapus dari sistem.*",
        parse_mode="Markdown",
        reply_markup=get_main_menu(chat_id, db)
    )

@bot.message_handler(func=lambda msg: msg.text == "🔙 Batal")
def handle_cancel_logout(message):
    chat_id = message.chat.id
    db = load_db()
    bot.send_message(
        chat_id,
        "Kembali ke menu utama.",
        reply_markup=get_main_menu(chat_id, db)
    )

# ==================== RUN SERVICE ====================

def shutdown_handler(sig, frame):
    print("\n🛑 Shutdown aman dipicu.")
    sys.exit(0)

signal.signal(signal.SIGINT, shutdown_handler)

if __name__ == "__main__":
    # Jalankan background monitoring thread
    t = threading.Thread(target=monitoring_loop, daemon=True)
    t.start()
    
    print("🚀 Bot Multi-User Controller Aktif & Polling Telegram Berjalan...")
    bot.infinity_polling()
