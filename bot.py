import os
import json
import asyncio
from datetime import datetime, date, time, timedelta
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv
from aiohttp import web

# โหลดค่าในไฟล์ .env (ถ้ามี)
load_dotenv()

# ---------- ตั้งค่า ----------
TOKEN = os.getenv("DISCORD_BOT_TOKEN")
TIMEZONE = ZoneInfo("Asia/Bangkok")
STATE_FILE = "bot_state.json"
DASHBOARD_HOST = os.getenv("DASHBOARD_HOST", "0.0.0.0")
DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "8080"))
DASHBOARD_DIR = os.path.join(os.path.dirname(__file__), "dashboard")

# เวลาในภาพ: รอบแรกนับจากเวลาเปิด และรอบถัดไปใช้ระยะห่างตามตาราง
SCHEDULES = {
    "กล่องพิเศษ": {"first": 67, "interval": 67, "count": 11},
    "จุดขายสารสกัด": {"first": 30, "interval": 60, "count": 12},
    "กล่องลูป": {"first": 60, "interval": 120, "count": 6},
    "กล่องเทีย": {"first": 30, "interval": 51, "count": 12},
    "กล่อง All": {"first": 50, "interval": 71, "count": 11},
}

COLORS = {
    "กล่องพิเศษ": 0x9B59B6,
    "จุดขายสารสกัด": 0x3498DB,
    "กล่องลูป": 0x2ECC71,
    "กล่องเทีย": 0xE67E22,
    "กล่อง All": 0xF1C40F,
}

def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return {
                "start_time": data.get("start_time"),
                "start_date": data.get("start_date"),
                "channel_id": data.get("channel_id"),
                "last_reset_key": data.get("last_reset_key"),
            }
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {
            "start_time": None,
            "start_date": None,
            "channel_id": None,
            "last_reset_key": None,
        }

state = load_state()

def save_state():
    temp_file = STATE_FILE + ".tmp"
    with open(temp_file, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(temp_file, STATE_FILE)

def parse_hhmm(value: str):
    try:
        parsed = datetime.strptime(value.strip(), "%H:%M").time()
        return parsed
    except ValueError:
        return None

def get_start_datetime():
    if not state["start_time"] or not state["start_date"]:
        return None
    try:
        d = date.fromisoformat(state["start_date"])
        t = parse_hhmm(state["start_time"])
        if t is None:
            return None
        return datetime.combine(d, t, tzinfo=TIMEZONE)
    except (ValueError, TypeError):
        return None

def next_reset_after(moment: datetime):
    """หาเวลารีประเทศครั้งถัดไปที่อยู่หลังเวลาเริ่ม"""
    candidates = []
    for day_offset in (0, 1, 2):
        target_date = moment.date() + timedelta(days=day_offset)
        for hour in (6, 18):
            reset_at = datetime.combine(target_date, time(hour=hour), tzinfo=TIMEZONE)
            if reset_at > moment:
                candidates.append(reset_at)
    return min(candidates) if candidates else None

def build_schedule():
    start = get_start_datetime()
    if start is None:
        return {}
    reset_at = next_reset_after(start)
    if reset_at is None:
        return {}
    result = {}
    for name, cfg in SCHEDULES.items():
        times = []
        for i in range(cfg["count"]):
            event_time = start + timedelta(minutes=cfg["first"] + i * cfg["interval"])
            # แสดงเฉพาะรอบที่เกิดก่อนเวลารีประเทศครั้งถัดไป
            if event_time < reset_at:
                times.append(event_time)
            else:
                break
        result[name] = times
    return result

def fmt_time(dt: datetime):
    return dt.strftime("%H:%M")

def make_table_embed():
    start = get_start_datetime()
    schedule = build_schedule()
    reset_at = next_reset_after(start)

    embed = discord.Embed(
        title="🌍 ตารางเวลาเกิดรอบประเทศ",
        description=(
            f"🟢 **เวลาเปิดประเทศ:** `{state['start_time']} น.`\n"
            f"📅 **วันที่เริ่ม:** `{state['start_date']}`\n"
            f"⏰ **ตัดรอบที่:** `{fmt_time(reset_at)} น.` "
            f"({reset_at.strftime('%d/%m')})\n"
            "━━━━━━━━━━━━━━━━━━━━"
        ),
        color=0x5865F2,
        timestamp=datetime.now(TIMEZONE),
    )

    # แสดงทั้ง 5 ประเภทเรียงลงมา โดยแต่ละประเภทมีตาราง 2 คอลัมน์
    for name, times in schedule.items():
        if times:
            rows = ["รอบ  | เวลา", "-----+------"]
            rows.extend(
                f"{index:>2}   | {fmt_time(dt)}"
                for index, dt in enumerate(times, start=1)
            )
            value = "```text\n" + "\n".join(rows) + "\n```"
        else:
            value = "_ไม่มีรอบก่อนเวลารีประเทศ_"

        embed.add_field(
            name=f"✦ {name}  ·  {len(times)} รอบ",
            value=value,
            inline=False,
        )

    total = sum(len(items) for items in schedule.values())
    embed.add_field(
        name="📌 สรุปรอบ",
        value=f"ทั้งหมด **{total} รอบ** ก่อนรีประเทศ",
        inline=False,
    )
    embed.set_footer(text="ระบบรีประเทศ 06:00 และ 18:00 น. · เวลาไทย (UTC+7)")
    return embed


# ---------- เว็บ Dashboard ----------
def dashboard_payload():
    now = datetime.now(TIMEZONE)
    start = get_start_datetime()
    reset_at = next_reset_after(start) if start else None
    schedule = build_schedule()
    categories = []

    for name, times in schedule.items():
        events = []
        for index, event_time in enumerate(times, start=1):
            events.append({
                "round": index,
                "time": event_time.strftime("%H:%M:%S"),
                "iso": event_time.isoformat(),
                "timestamp": int(event_time.timestamp()),
            })

        upcoming = next((item for item in events if item["timestamp"] >= int(now.timestamp())), None)
        previous = None
        if upcoming:
            previous_candidates = [item for item in events if item["timestamp"] < upcoming["timestamp"]]
            previous = previous_candidates[-1] if previous_candidates else None

        categories.append({
            "name": name,
            "events": events,
            "upcoming": upcoming,
            "previous": previous,
            "count": len(events),
        })

    return {
        "ok": True,
        "now": now.isoformat(),
        "now_timestamp": int(now.timestamp()),
        "start_time": state.get("start_time"),
        "start_date": state.get("start_date"),
        "reset_at": reset_at.isoformat() if reset_at else None,
        "reset_label": reset_at.strftime("%H:%M น. · %d/%m") if reset_at else None,
        "categories": categories,
    }


async def dashboard_home(request):
    return web.FileResponse(os.path.join(DASHBOARD_DIR, "index.html"))


async def dashboard_api(request):
    return web.json_response(dashboard_payload())


async def start_dashboard():
    app = web.Application()
    app.router.add_get("/", dashboard_home)
    app.router.add_get("/logo.webp", lambda request: web.FileResponse(os.path.join(DASHBOARD_DIR, "assets", "unknown-logo.webp")))
    app.router.add_get("/api/state", dashboard_api)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, DASHBOARD_HOST, DASHBOARD_PORT)
    await site.start()
    print(f"Dashboard พร้อมใช้งาน: http://localhost:{DASHBOARD_PORT}")
    print(f"หากโฮสต์บน VPS ให้เปิดพอร์ต {DASHBOARD_PORT} เพื่อเข้าจากภายนอก")
    return runner


intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!", intents=intents)

async def send_notice(channel_id: int, embed: discord.Embed):
    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return
    try:
        await channel.send(embed=embed)
    except (discord.Forbidden, discord.HTTPException):
        pass

@bot.event
async def on_ready():
    try:
        synced = await bot.tree.sync()
        print(f"เข้าสู่ระบบเป็น {bot.user} | ซิงก์คำสั่ง {len(synced)} คำสั่ง")
    except Exception as exc:
        print(f"ซิงก์คำสั่งไม่สำเร็จ: {exc}")
    if not auto_reset_checker.is_running():
        auto_reset_checker.start()
    if not hasattr(bot, "dashboard_runner"):
        bot.dashboard_runner = await start_dashboard()

@bot.tree.command(name="เปิดประเทศ", description="ตั้งเวลาเปิดประเทศและสร้างตารางเวลา")
@app_commands.describe(เวลา="ใส่เวลาแบบ 24 ชั่วโมง เช่น 18:49")
async def open_country(interaction: discord.Interaction, เวลา: str):
    parsed = parse_hhmm(เวลา)
    if parsed is None:
        await interaction.response.send_message(
            "❌ รูปแบบเวลาไม่ถูกต้อง กรุณาใส่แบบ `HH:MM` เช่น `18:49`",
            ephemeral=True,
        )
        return

    now = datetime.now(TIMEZONE)
    state["start_time"] = parsed.strftime("%H:%M")
    state["start_date"] = now.date().isoformat()
    state["channel_id"] = interaction.channel_id
    save_state()

    await interaction.response.send_message(
        content="✅ ตั้งเวลาเปิดประเทศเรียบร้อยแล้ว!",
        embed=make_table_embed(),
    )

@bot.tree.command(name="แก้เวลา", description="เปลี่ยนเวลาเปิดประเทศและคำนวณตารางใหม่")
@app_commands.describe(เวลา="ใส่เวลาแบบ 24 ชั่วโมง เช่น 19:15")
async def edit_time(interaction: discord.Interaction, เวลา: str):
    parsed = parse_hhmm(เวลา)
    if parsed is None:
        await interaction.response.send_message(
            "❌ รูปแบบเวลาไม่ถูกต้อง กรุณาใส่แบบ `HH:MM` เช่น `19:15`",
            ephemeral=True,
        )
        return

    now = datetime.now(TIMEZONE)
    state["start_time"] = parsed.strftime("%H:%M")
    state["start_date"] = now.date().isoformat()
    state["channel_id"] = interaction.channel_id
    save_state()

    await interaction.response.send_message(
        content="🔄 แก้เวลาเปิดประเทศและคำนวณใหม่แล้ว!",
        embed=make_table_embed(),
    )

@bot.tree.command(name="ตาราง", description="แสดงตารางเวลาเกิดรอบทั้งหมด")
async def show_table(interaction: discord.Interaction):
    if get_start_datetime() is None:
        await interaction.response.send_message(
            "⏳ ยังไม่มีเวลาเปิดประเทศ กรุณาใช้ `/เปิดประเทศ` ก่อน",
            ephemeral=True,
        )
        return
    await interaction.response.send_message(embed=make_table_embed())

@bot.tree.command(name="รอบถัดไป", description="ดู 5 รอบถัดไปที่กำลังจะมาถึง")
async def next_rounds(interaction: discord.Interaction):
    if get_start_datetime() is None:
        await interaction.response.send_message(
            "⏳ ยังไม่มีเวลาเปิดประเทศ กรุณาใช้ `/เปิดประเทศ` ก่อน",
            ephemeral=True,
        )
        return

    now = datetime.now(TIMEZONE)
    upcoming = []
    for name, times in build_schedule().items():
        for index, dt in enumerate(times, start=1):
            if dt >= now:
                upcoming.append((dt, name, index))
    upcoming.sort(key=lambda item: item[0])

    if not upcoming:
        await interaction.response.send_message(
            "ไม่มีรอบที่เหลือจากตารางนี้แล้ว หากมีการเปิดประเทศรอบใหม่ให้ใช้ `/เปิดประเทศ`",
            ephemeral=True,
        )
        return

    embed = discord.Embed(
        title="⏭️ 5 รอบถัดไป",
        color=0x2ECC71,
        timestamp=now,
    )
    lines = []
    for dt, name, index in upcoming[:5]:
        day_text = "วันนี้" if dt.date() == now.date() else "วันถัดไป"
        lines.append(f"**{fmt_time(dt)} น.** · {name} รอบ {index} · {day_text}")
    embed.description = "\n".join(lines)
    await interaction.response.send_message(embed=embed)

@bot.tree.command(name="รีเซ็ต", description="ล้างเวลาเปิดประเทศและตารางด้วยตัวเอง")
async def manual_reset(interaction: discord.Interaction):
    state["start_time"] = None
    state["start_date"] = None
    state["channel_id"] = interaction.channel_id
    save_state()

    embed = discord.Embed(
        title="♻️ รีเซ็ตตารางเรียบร้อย",
        description="ล้างตารางเวลาเก่าแล้ว\nเมื่อทราบเวลาเปิดประเทศใหม่ ให้ใช้ `/เปิดประเทศ`",
        color=0xE67E22,
    )
    await interaction.response.send_message(embed=embed)

@tasks.loop(seconds=10)
async def auto_reset_checker():
    now = datetime.now(TIMEZONE)
    if now.hour not in (6, 18) or now.minute != 0:
        return

    reset_key = now.strftime("%Y-%m-%d-%H")
    if state.get("last_reset_key") == reset_key:
        return

    state["last_reset_key"] = reset_key
    state["start_time"] = None
    state["start_date"] = None
    save_state()

    channel_id = state.get("channel_id")
    if channel_id:
        embed = discord.Embed(
            title="🔄 รีประเทศอัตโนมัติ",
            description=(
                f"ถึงเวลารีประเทศ **{now.strftime('%H:%M')} น.** แล้ว\n"
                "ล้างตารางเวลาเก่าเรียบร้อย\n\n"
                "เมื่อประเทศเปิดและทราบเวลาแล้ว ให้ใช้ `/เปิดประเทศ` เพื่อตั้งตารางใหม่"
            ),
            color=0xE67E22,
            timestamp=now,
        )
        await send_notice(channel_id, embed)

@auto_reset_checker.before_loop
async def before_reset_checker():
    await bot.wait_until_ready()

if not TOKEN:
    raise RuntimeError(
        "ไม่พบ DISCORD_BOT_TOKEN กรุณาตั้งค่า Token ในไฟล์ .env หรือ Environment Variables"
    )

bot.run(TOKEN)
