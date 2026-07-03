#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
美签预约自动化脚本 (Python + Chrome + cliclick + OCR)
分阶段状态机设计:
  PHASE_NAVIGATE   -> 打开Chrome → 处理Cloudflare/Queue/Error1015 → 到达登录页
  PHASE_LOGIN      -> 填写账号密码 → 点击登录 → 处理登录后Cloudflare
  PHASE_SECURITY   -> 匹配密保问题 → 填写 → 提交
  PHASE_DASHBOARD  -> 成功进入主页，持续监控

使用说明:
1. 确保已安装依赖: brew install cliclick tesseract
2. 首次运行请校准坐标: python3 visa_bot.py --calibrate
3. 测试OCR: python3 visa_bot.py --test-ocr
4. 正常运行: python3 visa_bot.py
"""

import subprocess
import time
import os
import sys
import json
import argparse
import random

# ==================== 用户配置区 ====================
URL = "https://www.usvisascheduling.com"
USERNAME = "jiangzixi1527435659"
PASSWORD = "!CKXjzx1305."
PET = "caokexin"
FOOD = "jiangzixi"
HERO = "caokexinjiangzixi"

# 坐标配置文件路径
CONFIG_PATH = os.path.expanduser("~/.visa_bot_config.json")

# 本地缓存目录 (截图、OCR 结果)
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(SCRIPT_DIR, "cache")
os.makedirs(CACHE_DIR, exist_ok=True)

# 阶段跟踪：当前阶段编号 + 各阶段截图计数
CURRENT_PHASE = "0"
PHASE_COUNTERS = {}

# 默认坐标 (基于 Chrome 全屏模式, 屏幕物理像素坐标，左下角原点，Quartz 坐标系)
# 重要: 改为全屏后所有坐标需重新校准！运行: python3 visa_bot.py --calibrate
# 物理分辨率 2940x1912, cliclick 逻辑分辨率 1470x956, 坐标系转换由代码自动处理
DEFAULT_COORDS = {
    "username_field": [2275, 625],   # User Details 右侧 Username 输入框
    "password_field": [2275, 509],   # User Details 右侧 Password 输入框
    "login_button":   [2275, 593],   # Sign In 按钮
    "captcha_box":    [1169, 625],   # Cloudflare "Verify you are human" 复选框中心
    "security_q1":    [2285, 1283],   # 密保页面第1个输入框（从上到下）
    "security_q2":    [2285, 1161],   # 密保页面第2个输入框（从上到下）
    "security_submit":[2285, 1119],   # 密保提交按钮
}

# ==================== 工具函数 ====================

def run(cmd, capture=True, timeout=30):
    """执行 shell 命令"""
    try:
        result = subprocess.run(cmd, shell=True, capture_output=capture, text=True, timeout=timeout)
        return result.stdout.strip(), result.stderr.strip(), result.returncode
    except subprocess.TimeoutExpired:
        return "", "timeout", 1


def detect_screen_metrics():
    """检测屏幕逻辑尺寸和物理尺寸，返回 (logic_w, logic_h, phys_w, phys_h, scale)"""
    # 逻辑尺寸（cliclick 使用的坐标范围，左下角原点）
    out, _, rc = run('''osascript -e 'tell application "Finder"' -e 'set b to bounds of window of desktop' -e 'return (item 3 of b as string) & "," & (item 4 of b as string)' -e 'end tell' ''')
    if rc == 0 and "," in out:
        logic_w, logic_h = map(int, out.strip().split(","))
    else:
        logic_w, logic_h = 1470, 956

    # 物理尺寸：通过临时截图检测（screencapture 输出物理像素）
    tmp_path = os.path.join(CACHE_DIR, ".screen_metrics.png")
    run(f"screencapture -x '{tmp_path}'")
    phys_w, phys_h = logic_w * 2, logic_h * 2
    if os.path.exists(tmp_path):
        sips_out, _, _ = run(f"sips -g pixelWidth -g pixelHeight '{tmp_path}'")
        for line in sips_out.splitlines():
            if "pixelWidth:" in line:
                try:
                    phys_w = int(line.split(":")[-1].strip())
                except ValueError:
                    pass
            elif "pixelHeight:" in line:
                try:
                    phys_h = int(line.split(":")[-1].strip())
                except ValueError:
                    pass
        try:
            os.remove(tmp_path)
        except Exception:
            pass

    scale = phys_w / logic_w if logic_w > 0 else 2.0
    return logic_w, logic_h, phys_w, phys_h, scale


# 运行时自动检测屏幕参数
SCREEN_LOGIC_W, SCREEN_LOGIC_H, SCREEN_PHYS_W, SCREEN_PHYS_H, SCREEN_SCALE = detect_screen_metrics()
print(f"[*] 屏幕参数: 物理={SCREEN_PHYS_W}x{SCREEN_PHYS_H}, 逻辑={SCREEN_LOGIC_W}x{SCREEN_LOGIC_H}, DPR={SCREEN_SCALE}")


def phys_to_cliclick(px, py):
    """
    将物理像素坐标（左下角原点，如 2940x1912）转换为 cliclick 逻辑坐标（左下角原点，如 1470x956）。
    DEFAULT_COORDS 中保存的均为物理像素坐标（macOS Quartz 坐标系，左下角原点）。
    """
    lx = int(px / SCREEN_SCALE)
    ly = int(py / SCREEN_SCALE)
    return lx, ly


def set_phase(phase_name):
    """设置当前阶段编号，用于截图命名"""
    global CURRENT_PHASE
    CURRENT_PHASE = str(phase_name)
    if CURRENT_PHASE not in PHASE_COUNTERS:
        PHASE_COUNTERS[CURRENT_PHASE] = 0

def clear_cache():
    """清空 cache 目录，用于脚本启动或重新回到阶段1时"""
    global PHASE_COUNTERS
    PHASE_COUNTERS = {}
    if os.path.isdir(CACHE_DIR):
        for f in os.listdir(CACHE_DIR):
            try:
                os.remove(os.path.join(CACHE_DIR, f))
            except Exception:
                pass
    print("[*] cache 目录已清空")

def notify(title, message):
    """发送 macOS 通知"""
    run(f'''osascript -e 'display notification "{message}" with title "{title}"' ''')

def check_deps():
    """检查依赖"""
    missing = []
    for dep in ["cliclick", "tesseract"]:
        _, _, rc = run(f"which {dep}")
        if rc != 0:
            missing.append(dep)
    if missing:
        print(f"[!] 缺少依赖: {', '.join(missing)}")
        print(f"[*] 正在尝试自动安装: brew install {' '.join(missing)}")
        out, err, rc = run(f"brew install {' '.join(missing)}", timeout=120)
        if rc != 0:
            print(f"[!] 安装失败，请手动执行: brew install {' '.join(missing)}")
            sys.exit(1)
        print("[+] 依赖安装完成")

def load_coords():
    """加载坐标配置"""
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r") as f:
            saved = json.load(f)
        coords = DEFAULT_COORDS.copy()
        coords.update(saved)
        return coords
    return DEFAULT_COORDS.copy()

def save_coords(coords):
    """保存坐标配置"""
    with open(CONFIG_PATH, "w") as f:
        json.dump(coords, f, indent=2, ensure_ascii=False)
    print(f"[+] 坐标已保存到 {CONFIG_PATH}")

def calibrate():
    """交互式坐标校准 (全屏模式，屏幕绝对坐标)"""
    print("=" * 50)
    print("坐标校准模式")
    print("=" * 50)
    print("Chrome 将进入全屏模式，坐标为屏幕绝对像素值")
    print("请按提示将鼠标移到目标位置，按 Enter 后等待 3 秒自动记录")
    print("=" * 50)

    fix_chrome_window()
    time.sleep(2)

    coords = load_coords()
    items = [
        ("username_field", "用户名输入框 (Username)"),
        ("password_field", "密码输入框 (Password)"),
        ("login_button", "登录/Sign In 按钮"),
        ("captcha_box", "Cloudflare 验证复选框位置 (页面中央偏上)"),
        ("security_q1", "密保页面第1个输入框 (最上面的输入框)"),
        ("security_q2", "密保页面第2个输入框 (第2个输入框)"),
        ("security_submit", "密保问题提交按钮"),
        ("continue_btn", "通用 Continue/继续/Agree 按钮"),
    ]

    for key, desc in items:
        current = coords.get(key, DEFAULT_COORDS.get(key, [0, 0]))
        print(f"\n[{key}] {desc}")
        print(f"    当前坐标: {current}")
        input("    请将鼠标移到目标位置，然后按 Enter 记录...")
        print("    3 秒后记录鼠标位置...")
        time.sleep(3)
        out, _, rc = run("cliclick p")
        if rc == 0:
            try:
                x, y = out.strip().split(",")
                # cliclick 返回逻辑坐标（左下角原点），转换为物理像素（左下角原点，与 DEFAULT_COORDS 一致）
                logic_x = float(x)
                logic_y = float(y)
                phys_x = int(logic_x * SCREEN_SCALE)
                phys_y = int(logic_y * SCREEN_SCALE)
                coords[key] = [phys_x, phys_y]
                print(f"    -> 已更新为: [{phys_x}, {phys_y}]")
            except Exception as e:
                print(f"    [!] 记录失败: {e}")
        else:
            print(f"    [!] 获取坐标失败: {out}")

    save_coords(coords)
    print("\n[+] 校准完成！")

def fix_chrome_window():
    """将 Chrome 窗口最大化并进入 macOS 全屏模式"""
    # 1. 先最大化窗口 bounds 到屏幕大小
    script = '''
tell application "Finder"
    set screenBounds to bounds of window of desktop
    set screenW to item 3 of screenBounds
    set screenH to item 4 of screenBounds
end tell
tell application "Google Chrome"
    activate
    if (count of windows) = 0 then
        make new window
    end if
    set bounds of front window to {0, 0, screenW, screenH}
end tell
'''
    run(f"osascript -e '{script}'")
    time.sleep(1)

    # 2. 通过 System Events 进入 macOS 全屏 (Space 模式)
    script2 = '''
tell application "System Events"
    tell process "Google Chrome"
        if exists front window then
            set value of attribute "AXFullScreen" of front window to true
        end if
    end tell
end tell
'''
    run(f"osascript -e '{script2}'")
    time.sleep(2)

def open_chrome(url=URL):
    """唤起 Chrome 并访问 URL，然后全屏"""
    print(f"[*] 唤起 Chrome → {url}")
    script = f'''
tell application "Google Chrome"
    activate
    if (count of windows) = 0 then
        make new window
    end if
    set URL of active tab of front window to "{url}"
end tell
'''
    run(f"osascript -e '{script}'")
    time.sleep(4)
    fix_chrome_window()

def close_current_tab():
    """关闭当前标签页"""
    print("[*] 关闭当前标签页...")
    script = '''
tell application "Google Chrome"
    tell front window
        if (count of tabs) > 1 then
            close active tab
        else
            close
        end if
    end tell
end tell
'''
    run(f"osascript -e '{script}'")
    time.sleep(1)

def screenshot():
    """截图 Chrome 窗口固定区域，按 阶段-序号.png 命名"""
    global PHASE_COUNTERS
    PHASE_COUNTERS[CURRENT_PHASE] = PHASE_COUNTERS.get(CURRENT_PHASE, 0) + 1
    count = PHASE_COUNTERS[CURRENT_PHASE]
    name = f"{CURRENT_PHASE}-{count}.png"
    path = os.path.join(CACHE_DIR, name)
    run(f"screencapture -x '{path}'")
    print(f"    [截图] {name}")
    return path

def ocr(image_path=None):
    """OCR 识别，输出文件与截图同名（.txt）"""
    if image_path is None:
        count = PHASE_COUNTERS.get(CURRENT_PHASE, 1)
        image_path = os.path.join(CACHE_DIR, f"{CURRENT_PHASE}-{count}.png")

    basename = os.path.basename(image_path)           # e.g. "1-3.png"
    name_no_ext = basename.rsplit(".", 1)[0]           # e.g. "1-3"
    result_path = os.path.join(CACHE_DIR, name_no_ext)

    out, err, rc = run(f"tesseract '{image_path}' '{result_path}' -l eng+chi_sim 2>/dev/null")
    if rc != 0 or not os.path.exists(f"{result_path}.txt"):
        out, err, rc = run(f"tesseract '{image_path}' '{result_path}' -l eng 2>/dev/null")

    if os.path.exists(f"{result_path}.txt"):
        with open(f"{result_path}.txt", "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    return ""

def get_mouse_pos():
    """获取当前鼠标位置，返回物理像素坐标（左下角原点，与 DEFAULT_COORDS 一致）"""
    out, _, _ = run("cliclick p:", capture=True)
    current = out.strip()
    if "," in current:
        try:
            cx, cy = map(float, current.split(","))
            # cliclick 返回逻辑坐标（左下角原点），转换为物理坐标（左下角原点）
            phys_x = int(cx * SCREEN_SCALE)
            phys_y = int(cy * SCREEN_SCALE)
            return phys_x, phys_y
        except ValueError:
            pass
    return None, None

def human_move(target_x, target_y, steps=25):
    """
    模拟人类移动鼠标：分多步移动，每步带随机抖动和变速。
    target_x, target_y: 物理像素坐标（左下角原点，与 DEFAULT_COORDS 一致）。
    """
    # 当前鼠标位置（物理像素，左下角原点）
    cx, cy = get_mouse_pos()
    if cx is None:
        cx, cy = target_x, target_y

    # 起点随机偏移（模拟人类开始移动时的不精确性）
    cx += random.randint(-3, 3)
    cy += random.randint(-2, 2)

    for i in range(1, steps + 1):
        t = i / steps
        # 主路径：线性插值（物理坐标空间）
        base_x = cx + (target_x - cx) * t
        base_y = cy + (target_y - cy) * t

        # 添加随机抖动（中间步骤抖动更大，首尾更小）
        jitter_factor = 1.0 - abs(t - 0.5) * 2  # 0~1~0
        jitter_x = random.randint(-20, 20) * jitter_factor
        jitter_y = random.randint(-10, 10) * jitter_factor

        phys_x = int(base_x + jitter_x)
        phys_y = int(base_y + jitter_y)

        # 转换为 cliclick 逻辑坐标（左下角原点）后发送移动命令
        logic_x, logic_y = phys_to_cliclick(phys_x, phys_y)
        run(f"cliclick m:{logic_x},{logic_y}")
        # 随机延迟，模拟人类移动速度变化
        delay = random.uniform(0.015, 0.06)
        time.sleep(delay)

    # 最终精确到位
    final_lx, final_ly = phys_to_cliclick(target_x, target_y)
    run(f"cliclick m:{final_lx},{final_ly}")
    time.sleep(random.uniform(0.1, 0.3))

def click(x, y):
    """模拟人类移动鼠标到目标位置后点击。参数为物理像素坐标（左上角原点）。"""
    human_move(x, y)
    lx, ly = phys_to_cliclick(x, y)
    run(f"cliclick c:{lx},{ly}")
    time.sleep(random.uniform(0.2, 0.5))

def click_type(x, y, text):
    """模拟人类移动鼠标到输入框，点击并通过剪贴板粘贴输入文本"""
    click(x, y)
    time.sleep(0.3)
    # 全选并删除现有内容
    run("cliclick kp:cmd-a")
    time.sleep(0.1)
    run("cliclick kp:delete")
    time.sleep(0.1)
    # 使用 pbcopy + cmd+v 粘贴，避免特殊字符和 cliclick t: 的兼容问题
    subprocess.run(["pbcopy"], input=text, text=True, capture_output=True)
    time.sleep(0.1)
    run("cliclick kp:cmd-v")
    time.sleep(0.3)

def refresh_page():
    """刷新页面"""
    run("cliclick kd:cmd kd:r ku:r ku:cmd")
    time.sleep(2)

# ==================== 状态检测 ====================

def detect_state(text):
    """根据 OCR 文本判断页面状态"""
    t = text.lower()

    # 0. IP/账号被完全封禁 (比 Error 1015 更严重)
    if any(k in t for k in ["you have been blocked", "unable to access", "triggered the security solution", "online attacks"]):
        return "BLOCKED"

    if any(k in t for k in ["error 1015", "rate limited", "banned you temporarily", "you are being rate limited"]):
        return "ERROR_1015"

    if any(k in t for k in ["you are now in line", "estimated wait time", "virtual queue", "do not close your browser", "thank you for your patience"]):
        return "QUEUE"

    if any(k in t for k in ["performing security verification", "verifies you are not a bot", "security service", "malicious bots", "please wait", "checking your browser", "verify you are human"]):
        return "SECURITY_CHECK"

    if any(k in t for k in ["username", "password", "sign in", "login", "用户名", "密码"]):
        return "LOGIN"

    if any(k in t for k in ["security question", "密保", "security questions", "answer the following"]):
        return "SECURITY_QUESTIONS"

    if any(k in t for k in ["terms of use", "i agree", "同意", "使用条款", "privacy policy", "please read", "accept"]):
        return "TERMS"

    if any(k in t for k in ["schedule appointment", "reschedule", "appointment", "预约", "dashboard", "home", "welcome"]):
        return "DASHBOARD"

    if any(k in t for k in ["session expired", "session timed out", "your session has expired", "请重新登录"]):
        return "SESSION_EXPIRED"

    return "UNKNOWN"

def get_state():
    """截图并返回当前状态和OCR文本"""
    screenshot()
    text = ocr()
    state = detect_state(text)
    # 打印OCR摘要用于调试
    lines = [l for l in text.splitlines() if l.strip()]
    preview = " | ".join(lines[:6])
    print(f"  [{time.strftime('%H:%M:%S')}] State={state} | OCR: {preview[:160]}...")
    return state, text

# ==================== 阶段处理函数 ====================

def handle_error_1015():
    """Error 1015: 关闭标签页，等待后重新打开"""
    print("[!] Error 1015 (Rate Limited)")
    close_current_tab()
    print("[*] 等待 5 秒后重新打开...")
    time.sleep(5)
    open_chrome()
    time.sleep(5)

def handle_blocked():
    """
    Cloudflare 'You have been blocked' 页面。
    策略: 彻底退出 Chrome，等待较长冷却时间后重新执行。
    """
    print("[!] ================================================")
    print("[!] Cloudflare: You have been blocked!")
    print("[!] 彻底退出 Chrome，清除会话...")
    print("[!] ================================================")

    # 1. 通过 AppleScript 优雅退出
    run('osascript -e \'tell application "Google Chrome" to quit\'')
    time.sleep(2)
    # 2. 强制确保进程已结束
    run('pkill -f "Google Chrome" || true')
    time.sleep(1)

    # 3. 较长冷却时间 (30秒)，降低再次触发风控的概率
    print("[*] 冷却等待 30 秒...")
    time.sleep(30)

    print("[*] 重新唤起 Chrome...")
    open_chrome()
    time.sleep(6)

def handle_queue():
    """排队页: 等待约60秒后主动刷新，直到进入下一步"""
    print("[*] 排队中，等待60秒后刷新页面...")
    time.sleep(60)
    print("[*] 主动刷新页面...")
    run("osascript -e 'tell application \"Google Chrome\" to tell active tab of front window to reload'")
    time.sleep(4)

def handle_cloudflare(coords, context="导航"):
    """
    统一处理 Cloudflare 安全验证。
    策略: 先静默等待自动验证完成，若未通过再点击复选框。
    context: 用于日志标识当前阶段（导航/登录后等）
    返回: True=验证已通过, False=仍卡在验证页
    """
    print(f"[*] [{context}] Cloudflare 安全验证中...")

    # 阶段A: 先静默等待，让 Cloudflare 自动验证有机会完成
    print(f"[*] [{context}] 先等待自动验证 (最多24秒)...")
    for i in range(3):
        time.sleep(8)
        state, text = get_state()
        if state != "SECURITY_CHECK":
            print(f"[+] [{context}] Cloudflare 自动验证已通过")
            return True
        print(f"[*] [{context}] 自动验证进行中... ({i+1}/3)")

    # 阶段B: 自动验证未通过，点击复选框
    print(f"[*] [{context}] 自动验证未完成，准备点击复选框...")
    max_click_rounds = 4  # 最多尝试4次点击
    for i in range(max_click_rounds):
        x, y = coords["captcha_box"]
        print(f"[*] [{context}] 点击复选框 (第{i+1}次) @ ({x},{y})")
        click(x, y)

        # 点击后等待验证完成
        for _ in range(4):
            time.sleep(4)
            state, text = get_state()
            if state != "SECURITY_CHECK":
                print(f"[+] [{context}] 点击后验证已通过")
                return True

        print(f"[*] [{context}] 点击后仍在验证页，准备重试...")

    print(f"[!] [{context}] Cloudflare 验证多次尝试仍未通过，继续等待...")
    return False

def navigate_to_login(coords):
    """
    阶段1: 从打开页面到到达登录页。
    处理路径: 打开 → Cloudflare验证 → Queue排队 → Error1015重试 → 登录页
    每次进入阶段1都会清空 cache，重新开始记录。
    """
    clear_cache()
    set_phase("1")
    print("\n========== 阶段1: 导航到登录页 ==========")
    open_chrome()
    time.sleep(5)

    while True:
        state, text = get_state()

        if state == "LOGIN":
            print("[+] 成功到达登录页")
            return True

        if state == "BLOCKED":
            handle_blocked()
            continue

        if state == "ERROR_1015":
            handle_error_1015()
            continue

        if state == "QUEUE":
            handle_queue()
            continue

        if state == "SECURITY_CHECK":
            handle_cloudflare(coords, context="导航")
            continue

        if state == "TERMS":
            print("[+] 导航中遇到 Terms 页，点击继续...")
            x, y = coords.get("continue_btn", [640, 520])
            click(x, y)
            time.sleep(4)
            continue

        if state == "DASHBOARD":
            print("[+] 意外直接进入 Dashboard（可能已登录）")
            return True

        print(f"[*] 导航中，当前状态: {state}，等待...")
        time.sleep(4)

def do_login(coords):
    """
    阶段2: 登录页填写并提交。
    返回: (next_state, text) 登录后的页面状态
    """
    set_phase("2")
    print("\n========== 阶段2: 登录 ==========")
    print("[+] 正在填写用户名和密码...")
    click_type(coords["username_field"][0], coords["username_field"][1], USERNAME)
    click_type(coords["password_field"][0], coords["password_field"][1], PASSWORD)

    print("[+] 点击登录按钮...")
    click(coords["login_button"][0], coords["login_button"][1])
    print("[*] 等待登录响应（最多30秒）...")

    # 等待登录后的状态，可能是: DASHBOARD / SECURITY_QUESTIONS / SECURITY_CHECK / LOGIN(失败) / TERMS
    start = time.time()
    while time.time() - start < 30:
        state, text = get_state()
        if state in ("DASHBOARD", "SECURITY_QUESTIONS", "TERMS"):
            return state, text
        if state == "SECURITY_CHECK":
            print("[*] 登录后遇到 Cloudflare 验证，处理中...")
            handle_cloudflare(coords, context="登录后")
            # 验证通过后继续检测新状态
            continue
        if state == "LOGIN":
            # 仍在登录页，可能登录失败或页面未跳转
            print("[*] 仍在登录页，等待跳转...")
            time.sleep(3)
            continue
        if state == "BLOCKED":
            handle_blocked()
            return "RETRY", ""
        if state == "ERROR_1015":
            handle_error_1015()
            return "RETRY", ""
        if state == "QUEUE":
            handle_queue()
            continue
        time.sleep(2)

    return "TIMEOUT", ""

def do_security_questions(text, coords):
    """
    阶段3: 密保问题页。
    页面上会显示3个密保问题中的2个，需要识别是哪2个，并按页面上下顺序填写。
    """
    set_phase("3")
    print("\n========== 阶段3: 密保问题 ==========")
    t = text.lower()

    # 密保问题映射: (关键词列表, 答案)
    questions = [
        (["pet", "宠物", "first", "current", "favorite pet"], PET),
        (["food", "食物", "favorite food", "eat"], FOOD),
        (["hero", "英雄", "childhood hero"], HERO),
    ]

    # 在 OCR 文本中查找每个问题的位置，按出现顺序排序（从上到下）
    matched = []
    for keywords, answer in questions:
        for k in keywords:
            idx = t.find(k.lower())
            if idx != -1:
                matched.append((idx, answer, keywords[0]))
                break

    # 按文本中出现位置排序（先出现的在上方）
    matched.sort(key=lambda x: x[0])

    # 页面上只有两个输入框，按从上到下的顺序填写
    input_coords = [
        coords.get("security_q1", [2285, 625]),   # 第1个输入框
        coords.get("security_q2", [2285, 751]),   # 第2个输入框
    ]

    filled = 0
    for i, (idx, answer, qname) in enumerate(matched[:2]):
        print(f"    -> 匹配到问题 '{qname}'，填写答案: {answer}")
        x, y = input_coords[i]
        click_type(x, y, answer)
        filled += 1
        time.sleep(0.5)

    if filled == 0:
        print("[!] 未能匹配到任何密保问题，请手动检查 OCR 结果")
        # 兜底：依次填写前两个答案
        print("[*] 尝试依次填写所有密保答案...")
        for i, (_, answer, _) in enumerate(questions[:2]):
            x, y = input_coords[i]
            click_type(x, y, answer)
            time.sleep(0.5)
    else:
        print(f"[+] 已匹配并填写 {filled} 个密保问题")

    # 点击提交
    print("[+] 点击提交按钮...")
    click(coords["security_submit"][0], coords["security_submit"][1])
    time.sleep(6)

def do_dashboard_monitor(coords):
    """
    阶段4: 已进入主页，持续监控状态。
    如果出现 Session 过期或掉线，自动处理。
    """
    set_phase("4")
    print("\n========== 阶段4: 已进入预约系统 ==========")
    notify("Visa Bot", "成功进入美签预约系统！")
    consecutive_dashboard = 0

    while True:
        state, text = get_state()

        if state == "DASHBOARD":
            consecutive_dashboard += 1
            if consecutive_dashboard % 3 == 0:
                print("[*] 系统在线监控中...")
            time.sleep(15)
            continue

        # 状态变化，需要处理
        consecutive_dashboard = 0

        if state == "SESSION_EXPIRED":
            print("[!] Session 过期，刷新页面...")
            refresh_page()
            time.sleep(6)
            continue

        if state == "LOGIN":
            print("[!] 已掉线到登录页，重新执行登录...")
            return "RELOGIN"

        if state == "BLOCKED":
            handle_blocked()
            return "RESTART"

        if state == "SECURITY_CHECK":
            handle_cloudflare(coords, context="主页监控")
            continue

        if state == "ERROR_1015":
            handle_error_1015()
            return "RESTART"

        if state == "QUEUE":
            handle_queue()
            continue

        print(f"[*] 主页监控中，状态: {state}，等待...")
        time.sleep(5)

# ==================== 主循环 ====================

def main_loop():
    coords = load_coords()
    print("=" * 50)
    print("美签预约自动化脚本启动")
    print("=" * 50)
    print(f"目标URL: {URL}")
    print(f"坐标配置: {CONFIG_PATH}")
    print(f"缓存目录: {CACHE_DIR}")
    print("按 Ctrl+C 停止")
    print("=" * 50)

    while True:
        try:
            # ---------- 阶段1: 导航到登录页 ----------
            navigate_to_login(coords)

            # ---------- 阶段2: 登录 ----------
            login_state, login_text = do_login(coords)

            if login_state == "RETRY":
                print("[!] 登录遇到 Error 1015，从头重试...")
                continue
            if login_state == "TIMEOUT":
                print("[!] 登录响应超时，刷新页面重试...")
                refresh_page()
                time.sleep(5)
                continue

            # ---------- 阶段3: 密保问题 (如果需要) ----------
            if login_state == "SECURITY_QUESTIONS":
                do_security_questions(login_text, coords)
                # 提交后可能进入 Dashboard 或再次遇到 Cloudflare
                post_sec_state, _ = get_state()
                if post_sec_state == "SECURITY_CHECK":
                    handle_cloudflare(coords, context="密保后")
                elif post_sec_state == "LOGIN":
                    print("[!] 密保提交后回到登录页，重新登录...")
                    continue

            # ---------- 阶段4: 主页监控 ----------
            monitor_result = do_dashboard_monitor(coords)
            if monitor_result == "RELOGIN":
                print("[*] 重新执行登录流程...")
                continue
            if monitor_result == "RESTART":
                print("[*] 从导航阶段重新开始...")
                continue

        except KeyboardInterrupt:
            print("\n[!] 用户中断脚本")
            break
        except Exception as e:
            print(f"[!] 主循环异常: {e}")
            time.sleep(5)

# ==================== 入口 ====================

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="美签预约自动化脚本")
    parser.add_argument("--calibrate", action="store_true", help="校准坐标")
    parser.add_argument("--test-ocr", action="store_true", help="测试截图OCR")
    args = parser.parse_args()

    check_deps()

    if args.calibrate:
        calibrate()
    elif args.test_ocr:
        clear_cache()
        set_phase("0")
        print("[*] 测试 OCR，请确保 Chrome 已打开...")
        fix_chrome_window()
        time.sleep(1)
        screenshot()
        text = ocr()
        print("=" * 50)
        print("OCR 结果:")
        print(text)
        print("=" * 50)
        print(f"检测状态: {detect_state(text)}")
    else:
        main_loop()
