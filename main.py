"""
cron: 0 */6 * * *
new Env("Linux.Do 签到")
"""

import os
import sys
import random
import time
import functools
from loguru import logger
from DrissionPage import ChromiumOptions, Chromium
from tabulate import tabulate
from curl_cffi import requests
from bs4 import BeautifulSoup
from notify import NotificationManager


def retry_decorator(retries=3, min_delay=5, max_delay=10):
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            for attempt in range(retries):
                try:
                    return func(*args, **kwargs)
                except Exception as e:
                    if attempt == retries - 1:  # 最后一次尝试
                        logger.error(f"函数 {func.__name__} 最终执行失败: {str(e)}")
                    logger.warning(
                        f"函数 {func.__name__} 第 {attempt + 1}/{retries} 次尝试失败: {str(e)}"
                    )
                    if attempt < retries - 1:
                        sleep_s = random.uniform(min_delay, max_delay)
                        logger.info(
                            f"将在 {sleep_s:.2f}s 后重试 ({min_delay}-{max_delay}s 随机延迟)"
                        )
                        time.sleep(sleep_s)
            return None

        return wrapper

    return decorator


os.environ.pop("DISPLAY", None)
os.environ.pop("DYLD_LIBRARY_PATH", None)

USERNAME = os.environ.get("LINUXDO_USERNAME")
PASSWORD = os.environ.get("LINUXDO_PASSWORD")
COOKIES = os.environ.get("LINUXDO_COOKIES", "").strip()  # 手动设置的 Cookie 字符串，优先使用
BROWSE_ENABLED = os.environ.get("BROWSE_ENABLED", "true").strip().lower() not in [
    "false",
    "0",
    "off",
]
if not USERNAME:
    USERNAME = os.environ.get("USERNAME")
if not PASSWORD:
    PASSWORD = os.environ.get("PASSWORD")

HOME_URL = "https://linux.do/"
LOGIN_URL = "https://linux.do/login"
SESSION_URL = "https://linux.do/session"
CSRF_URL = "https://linux.do/session/csrf"
CONNECT_URL = "https://connect.linux.do/"


class LinuxDoBrowser:
    def __init__(self) -> None:
        from sys import platform

        if platform == "darwin":
            platform_identifier = "Macintosh; Intel Mac OS X 10_15_7"
        elif platform == "win32":
            platform_identifier = "Windows NT 10.0; Win64; x64"
        else:
            platform_identifier = "X11; Linux x86_64"

        user_agent = (
            f"Mozilla/5.0 ({platform_identifier}) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
        )

        co = (
            ChromiumOptions()
            .headless(True)
            .incognito(True)
            .set_argument("--no-sandbox")
            .set_argument("--disable-dev-shm-usage")
        )
        co.set_user_agent(user_agent)
        self.browser = Chromium(co)
        self.page = self.browser.new_tab()
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": user_agent,
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Accept-Language": "zh-CN,zh;q=0.9",
            }
        )
        self.notifier = NotificationManager()

    @staticmethod
    def parse_cookie_string(cookie_str: str) -> list:
        """
        解析浏览器复制的 Cookie 字符串格式: "name1=value1; name2=value2"
        返回 DrissionPage 所需的 cookie 列表格式。
        """
        cookies = []
        for part in cookie_str.strip().split(";"):
            part = part.strip()
            if "=" in part:
                name, _, value = part.partition("=")
                cookies.append(
                    {
                        "name": name.strip(),
                        "value": value.strip(),
                        "domain": ".linux.do",
                        "path": "/",
                    }
                )
        return cookies

    def _verify_login_state(self, context: str, navigate: bool = True) -> bool:
        """校验登录状态，并输出诊断信息（不泄露敏感凭证）。"""
        if navigate:
            self.page.get(HOME_URL)
            time.sleep(5)
        try:
            user_ele = self.page.ele("@id=current-user", timeout=5)
        except Exception as e:
            logger.error(f"{context}验证异常: {str(e)} | title={self.page.title!r} url={self.page.url}")
            return False

        if user_ele:
            logger.info(f"{context}验证成功")
            return True
        if "avatar" in self.page.html:
            logger.info(f"{context}验证成功 (通过 avatar)")
            return True

        logger.error(
            f"{context}验证失败 (未找到 current-user) | title={self.page.title!r} url={self.page.url}"
        )
        return False

    def login_with_cookies(self, cookie_str: str) -> bool:
        """使用手动设置的 Cookie 直接登录，跳过账号密码流程"""
        logger.info("检测到手动 Cookie，尝试 Cookie 登录...")
        dp_cookies = self.parse_cookie_string(cookie_str)
        if not dp_cookies:
            logger.error("Cookie 解析失败或为空，无法使用 Cookie 登录")
            return False

        logger.info(f"成功解析 {len(dp_cookies)} 个 Cookie 条目")

        # 同步到 requests.Session（domain 使用 .linux.do 以覆盖 connect.linux.do）
        for ck in dp_cookies:
            self.session.cookies.set(ck["name"], ck["value"], domain=".linux.do")

        # 先打开首页建立域上下文，再注入 Cookie 并刷新
        self.page.get(HOME_URL)
        time.sleep(2)
        self.page.set.cookies(dp_cookies)
        logger.info("Cookie 设置完成，刷新 linux.do...")
        self.page.refresh()
        time.sleep(5)
        return self._verify_login_state("Cookie 登录", navigate=False)

    def login(self) -> bool:
        if not USERNAME or not PASSWORD:
            logger.error("未配置 LINUXDO_USERNAME / LINUXDO_PASSWORD，无法执行账号密码登录")
            return False

        logger.info("开始账号密码登录")
        headers = {
            "X-Requested-With": "XMLHttpRequest",
            "Referer": LOGIN_URL,
        }
        resp_csrf = self.session.get(CSRF_URL, headers=headers, impersonate="chrome136")
        if resp_csrf.status_code != 200:
            logger.error(f"获取 CSRF token 失败: {resp_csrf.status_code}")
            return False
        csrf_token = resp_csrf.json().get("csrf", "")
        logger.info(f"CSRF Token obtained: {csrf_token[:10]}...")

        logger.info("正在登录...")
        headers.update(
            {
                "X-CSRF-Token": csrf_token,
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "Origin": "https://linux.do",
            }
        )
        data = {
            "login": USERNAME,
            "password": PASSWORD,
            "second_factor_method": "1",
            "timezone": "Asia/Shanghai",
        }

        try:
            resp_login = self.session.post(
                SESSION_URL, data=data, impersonate="chrome136", headers=headers
            )
            if resp_login.status_code == 200:
                response_json = resp_login.json()
                if response_json.get("error"):
                    logger.error(f"登录失败: {response_json.get('error')}")
                    return False
                logger.info("登录成功!")
            else:
                logger.error(f"登录失败，状态码: {resp_login.status_code}")
                logger.error(resp_login.text)
                return False
        except Exception as e:
            logger.error(f"登录请求异常: {e}")
            return False

        logger.info("同步 Cookie 到 DrissionPage...")
        dp_cookies = [
            {"name": name, "value": value, "domain": ".linux.do", "path": "/"}
            for name, value in self.session.cookies.get_dict().items()
        ]
        self.page.set.cookies(dp_cookies)
        logger.info("Cookie 设置完成，导航至 linux.do...")
        return self._verify_login_state("账号密码登录")

    def _collect_topics(self) -> list:
        """收集主题链接，优先排入未读/新话题（借鉴 LinuxdoAssistant 策略）。"""
        list_area = self.page.ele("@id=list-area", timeout=8)
        if not list_area:
            return []

        rows = list_area.eles("css:tr.topic-list-item")
        preferred_urls = []
        normal_urls = []
        seen = set()

        for row in rows:
            title_ele = row.ele("css:a.title", timeout=0.5)
            if not title_ele:
                continue
            href = title_ele.attr("href")
            if not href or href in seen:
                continue
            seen.add(href)

            has_unread = bool(
                row.ele("css:.badge-notification.new-topic", timeout=0.1)
                or row.ele("css:.unread-posts", timeout=0.1)
                or row.ele("css:.badge-notification", timeout=0.1)
            )
            if has_unread:
                preferred_urls.append(href)
            else:
                normal_urls.append(href)

        # 兜底：若表格行未命中，直接取 .title 链接
        if not preferred_urls and not normal_urls:
            for ele in list_area.eles(".:title"):
                href = ele.attr("href")
                if href and href not in seen:
                    seen.add(href)
                    normal_urls.append(href)

        target_count = min(10, len(preferred_urls) + len(normal_urls))
        if target_count == 0:
            return []

        selected = []
        if preferred_urls:
            take_pref = min(target_count, len(preferred_urls))
            selected.extend(random.sample(preferred_urls, take_pref))
        remaining = target_count - len(selected)
        if remaining > 0 and normal_urls:
            selected.extend(random.sample(normal_urls, min(remaining, len(normal_urls))))

        logger.info(
            f"发现 {len(preferred_urls)} 个未读/新话题, {len(normal_urls)} 个普通话题，"
            f"本次选择 {len(selected)} 个进行浏览"
        )
        return selected

    def click_topic(self) -> bool:
        selected_urls = self._collect_topics()
        if not selected_urls:
            logger.error("未找到主题帖")
            return False
        for idx, url in enumerate(selected_urls, start=1):
            logger.info(f"[{idx}/{len(selected_urls)}] 打开帖子: {url}")
            self.click_one_topic(url)
        return True

    @retry_decorator()
    def click_one_topic(self, topic_url: str):
        new_page = self.browser.new_tab()
        try:
            new_page.get(topic_url)
            time.sleep(random.uniform(1.8, 3.2))
            if random.random() < 0.3:
                self.click_like(new_page)
            self.browse_post(new_page)
        finally:
            try:
                new_page.close()
            except Exception:
                pass

    def browse_post(self, page):
        """拟人化随机抖动滚动，并确保单帖有足够阅读时长以触发 Discourse timings。"""
        prev_url = None
        start_time = time.time()
        min_read_seconds = random.uniform(8.0, 12.0)

        for step_idx in range(10):
            base_step = 650
            scroll_distance = max(200, int(base_step * random.uniform(0.7, 1.3)))
            logger.info(f"向下滚动 {scroll_distance} 像素...")
            page.run_js(
                f"window.scrollBy(0, {scroll_distance});"
                "window.dispatchEvent(new Event('scroll'));"
            )

            elapsed = time.time() - start_time
            at_bottom = page.run_js(
                "return window.scrollY + window.innerHeight >= document.body.scrollHeight - 20;"
            )
            current_url = page.url
            if current_url != prev_url:
                prev_url = current_url
            elif at_bottom and elapsed >= min_read_seconds:
                logger.success(f"已到达页面底部且阅读 {elapsed:.1f}s，退出浏览")
                break

            if step_idx >= 3 and elapsed >= min_read_seconds and random.random() < 0.08:
                logger.success(f"随机退出浏览（已阅读 {elapsed:.1f}s）")
                break

            wait_time = random.uniform(2.0, 4.2)
            time.sleep(wait_time)

    def get_connect_info(self) -> list:
        """获取 connect.linux.do 统计数据，返回 [(项目, 当前, 要求), ...]。"""
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        try:
            resp = self.session.get(
                CONNECT_URL, headers=headers, impersonate="chrome136", timeout=15
            )
            if resp.status_code != 200:
                logger.warning(f"获取 Connect Info 状态码异常: {resp.status_code}")
                return []
            soup = BeautifulSoup(resp.text, "html.parser")
            rows = soup.select("table tr")
            info = []
            for row in rows:
                cells = row.select("td")
                if len(cells) >= 3:
                    project = cells[0].text.strip()
                    current = cells[1].text.strip() or "0"
                    requirement = cells[2].text.strip() or "0"
                    info.append((project, current, requirement))
            return info
        except Exception as e:
            logger.warning(f"获取 Connect Info 异常: {e}")
            return []

    @staticmethod
    def _parse_num(val: str):
        try:
            return int(val.replace(",", "").strip())
        except ValueError:
            return None

    def log_connect_comparison(self, before_info: list, after_info: list) -> str:
        """打印运行前后的 Connect Info 对比表，并返回简要文本摘要。"""
        if not after_info and not before_info:
            logger.warning("未获取到 Connect Info（新号或 Cookie 权限不足）")
            return ""

        before_map = {proj: cur for proj, cur, _ in before_info}
        table_rows = []
        diff_highlights = []

        target_info = after_info if after_info else before_info
        for proj, cur_after, req in target_info:
            cur_before = before_map.get(proj, cur_after)
            n_before = self._parse_num(cur_before)
            n_after = self._parse_num(cur_after)
            if n_before is not None and n_after is not None:
                delta = n_after - n_before
                delta_str = f"+{delta}" if delta > 0 else str(delta)
                if delta != 0:
                    diff_highlights.append(f"{proj}: {cur_before} -> {cur_after} ({delta_str})")
            else:
                delta_str = "0" if cur_before == cur_after else f"{cur_before}->{cur_after}"
            table_rows.append([proj, cur_before, cur_after, delta_str, req])

        logger.info("--------------Connect Info 效果对比-----------------")
        logger.info(
            "\n"
            + tabulate(
                table_rows,
                headers=["项目", "运行前", "运行后", "变化", "要求"],
                tablefmt="pretty",
            )
        )
        return " | ".join(diff_highlights) if diff_highlights else "各项指标暂无变化（可能受统计缓存延迟影响）"

    def run(self):
        try:
            if COOKIES:
                login_res = self.login_with_cookies(COOKIES)
                if not login_res and USERNAME and PASSWORD:
                    logger.warning("Cookie 登录失败，回退尝试账号密码登录...")
                    login_res = self.login()
            else:
                login_res = self.login()

            if not login_res:
                logger.error("登录失败，终止本次签到任务")
                sys.exit(1)

            before_info = self.get_connect_info()

            if BROWSE_ENABLED:
                click_topic_res = self.click_topic()
                if not click_topic_res:
                    logger.error("点击主题失败，程序终止")
                    sys.exit(1)
                logger.info("完成浏览任务")

            after_info = self.get_connect_info()
            diff_summary = self.log_connect_comparison(before_info, after_info)
            self.send_notifications(BROWSE_ENABLED, diff_summary)
        finally:
            try:
                self.page.close()
            except Exception:
                pass
            try:
                self.browser.quit()
            except Exception:
                pass

    def click_like(self, page):
        try:
            like_button = page.ele(".discourse-reactions-reaction-button", timeout=2)
            if like_button:
                logger.info("找到未点赞的帖子，准备点赞")
                like_button.click()
                logger.info("点赞成功")
                time.sleep(random.uniform(1, 2))
            else:
                logger.info("帖子可能已经点过赞了")
        except Exception as e:
            logger.error(f"点赞失败: {str(e)}")

    def send_notifications(self, browse_enabled: bool, diff_summary: str = ""):
        """发送签到通知"""
        user_label = USERNAME or "Cookie用户"
        status_msg = f"✅每日登录成功: {user_label}"
        if browse_enabled:
            status_msg += " + 浏览任务完成"
        if diff_summary:
            status_msg += f"\n📊 统计变化: {diff_summary}"

        self.notifier.send_all("LINUX DO", status_msg)


if __name__ == "__main__":
    if not COOKIES and (not USERNAME or not PASSWORD):
        print("请设置 LINUXDO_COOKIES（Cookie 登录），或同时设置 USERNAME 和 PASSWORD（账号密码登录）")
        sys.exit(1)
    browser = LinuxDoBrowser()
    browser.run()
