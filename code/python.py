import ast
import os
import re
import threading
import time

from android_utils import run_on_ui_thread
from base_plugin import BasePlugin
from client_utils import (
    get_last_fragment,
    get_messages_controller,
    get_selected_account,
    get_user_config,
    send_document,
)
from file_utils import (
    delete_file,
    ensure_dir_exists,
    get_cache_dir,
    get_plugins_dir,
    read_file,
    write_file,
)
from typing import Any, Dict
from ui.bulletin import BulletinHelper
from ui.settings import Divider, Header, Switch, Text

from java import dynamic_proxy, jclass
from android.os import Bundle

__id__ = "plugin_share"
__name__ = "Plugin Share"
__description__ = "Share all installed plugins at once to any chat."
__author__ = "@itNotMax - @MaxExteraPlugins"
__version__ = "2.0.6"
__min_version__ = "12.10.6"
__icon__ = "MaxExteraPluginsStickers/12"


_META_KEYS = (
    "__name__",
    "__description__",
    "__version__",
    "__author__",
    "__id__",
)
_META_RE = re.compile(
    r'^[ \t]*(__name__|__description__|__version__|__author__|__id__)[ \t]*=[ \t]*([\'"])((?:\\.|(?!\2).)*)\2',
    re.MULTILINE,
)


def _parse_plugin_meta(file_path: str) -> Dict[str, str]:
    meta = {}
    try:
        header = ""
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as fp:
                header = fp.read(8192)
        except Exception:
            header = read_file(file_path) or ""

        if not header:
            return meta

        for m in _META_RE.finditer(header):
            key, val = m.group(1), m.group(3)
            if key not in meta:
                try:
                    val = val.replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"').replace("\\'", "'")
                except Exception:
                    pass
                meta[key] = val

        if "__name__" in meta and "__version__" in meta:
            return meta

        if file_path.lower().endswith(".elyx"):
            return meta

        source = read_file(file_path)
        if not source:
            return meta
        tree = ast.parse(source)
        for node in ast.iter_child_nodes(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in _META_KEYS:
                        if isinstance(node.value, ast.Constant):
                            meta[target.id] = str(node.value.value)
    except Exception:
        pass
    return meta


def _build_caption(meta: Dict[str, str], file_name: str,
                   show_name=True, show_version=True,
                   show_desc=True, show_author=True) -> str:
    parts = []
    name = meta.get("__name__", "")
    version = meta.get("__version__", "")
    description = meta.get("__description__", "")
    author = meta.get("__author__", "")

    if show_name and name:
        line = f"📦 {name}"
        if show_version and version:
            line += f"  v{version}"
        parts.append(line)
    elif show_version and version:
        parts.append(f"📦 v{version}")

    if show_desc and description:
        parts.append(f"📝 {description}")
    if show_author and author:
        parts.append(f"👤 {author}")

    if not parts:
        parts.append(f"📦 {file_name}")

    caption = "\n".join(parts)
    if len(caption) > 1024:
        caption = caption[:1021] + "..."
    return caption


def _build_topic_reply(peer_id, topic_id, account=None):
    if not topic_id or topic_id <= 1:
        return None
    try:
        from org.telegram.messenger import MessageObject, MessagesController, UserConfig
        acc = int(UserConfig.selectedAccount) if account is None else int(account)
        chat_id = int(-peer_id)
        topic = MessagesController.getInstance(acc).getTopicsController().findTopic(chat_id, int(topic_id))
        if topic is None or topic.topicStartMessage is None:
            return None
        obj = MessageObject(acc, topic.topicStartMessage, False, False)
        if obj.messageOwner is None:
            return None
        _ = obj.getId()
        obj.isTopicMainMessage = True
        return obj
    except Exception:
        return None


def _collect_plugin_files(plugins_dir: str):
    plugin_files = []
    py_files = []
    try:
        for entry in os.listdir(plugins_dir):
            full = os.path.join(plugins_dir, entry)
            if not os.path.isfile(full):
                continue
            if entry.startswith(".") or entry.startswith("_"):
                continue
            lower = entry.lower()
            if lower.endswith(".plugin") or lower.endswith(".elyx"):
                plugin_files.append(full)
            elif lower.endswith(".py"):
                py_files.append(full)
    except Exception:
        pass
    return plugin_files if plugin_files else py_files


def _prepare_share_file(source_path: str, cache_dir: str):
    lower = source_path.lower()
    if lower.endswith(".plugin") or lower.endswith(".elyx"):
        return source_path, False

    content = read_file(source_path)
    if content is None:
        return source_path, False

    base_name = os.path.basename(source_path)
    plugin_name = base_name.rsplit(".py", 1)[0] if base_name.lower().endswith(".py") else base_name
    share_path = os.path.join(cache_dir, plugin_name + ".plugin")
    write_file(share_path, content)
    return share_path, True



# ============================================================
# MaxExteraPlugins Shared Author & Channel Subscription Module
# ============================================================
class AuthorChannelHelper:
    CONFIG_URL = "https://raw.githubusercontent.com/MaxExteraPlugins/config/main/links.json"
    GLOBAL_PREFS_NAME = "max_extera_plugins_global"
    HINT_TAG = "mep_sub_hint_cell"

    DEFAULT_LINKS = {
        "channel_username": "MaxExteraPlugins",
        "channel_url": "https://t.me/MaxExteraPlugins",
        "header": {"ru": "MaxExteraPlugins", "en": "MaxExteraPlugins"},
        "buttons": [
            {"title": {"ru": "Канал автора", "en": "Author's Channel"}, "icon": "msg_channel", "url": "https://t.me/MaxExteraPlugins"},
            {"title": {"ru": "Сообщить о баге", "en": "Report a bug"}, "icon": "msg_help", "url": "https://t.me/MaxExteraBot"}
        ]
    }

    _TEXTS = {
        "hint_title": {"ru": "MaxExteraPlugins", "en": "MaxExteraPlugins"},
        "hint_subtitle": {
            "ru": "Вы используете наши плагины — будем рады подписке!",
            "en": "You use our plugins — we'd appreciate your subscription!"
        },
        "settings_channel": {"ru": "Канал автора", "en": "Author's Channel"},
        "settings_bug_report": {"ru": "Сообщить о баге", "en": "Report a bug"}
    }

    @classmethod
    def is_ru(cls) -> bool:
        try:
            from org.telegram.messenger import LocaleController
            lang = str(LocaleController.getInstance().getCurrentLocale().getLanguage() or "").lower()
            return lang in ("ru", "be", "uk", "kk")
        except Exception:
            return True

    @classmethod
    def tr(cls, key: str) -> str:
        entry = cls._TEXTS.get(key, {})
        return entry.get("ru" if cls.is_ru() else "en", entry.get("en", key))

    def __init__(self, plugin, icon_sticker=None):
        self.plugin = plugin
        self.icon_sticker = icon_sticker or getattr(plugin, "__icon__", "MaxExteraPluginsStickers/1")
        self._stopped = False
        self._not_sub_verified = False
        self._recheck_on_resume = False
        self._dialogs_hooks = []

    def _get_global_prefs(self):
        try:
            from org.telegram.messenger import ApplicationLoader
            ctx = ApplicationLoader.applicationContext
            if ctx is not None:
                return ctx.getSharedPreferences(self.GLOBAL_PREFS_NAME, 0)
        except Exception:
            pass
        return None

    def _get_g_bool(self, key: str, default: bool = False) -> bool:
        try:
            prefs = self._get_global_prefs()
            if prefs is not None:
                return bool(prefs.getBoolean(key, default))
        except Exception:
            pass
        return default

    def _set_g_bool(self, key: str, val: bool):
        try:
            prefs = self._get_global_prefs()
            if prefs is not None:
                prefs.edit().putBoolean(key, bool(val)).apply()
        except Exception:
            pass

    def _get_g_long(self, key: str, default: int = 0) -> int:
        try:
            prefs = self._get_global_prefs()
            if prefs is not None:
                return int(prefs.getLong(key, int(default)))
        except Exception:
            pass
        return int(default)

    def _set_g_long(self, key: str, val: int):
        try:
            prefs = self._get_global_prefs()
            if prefs is not None:
                prefs.edit().putLong(key, int(val)).apply()
        except Exception:
            pass

    def _get_g_str(self, key: str, default=None):
        try:
            prefs = self._get_global_prefs()
            if prefs is not None:
                return prefs.getString(key, default)
        except Exception:
            pass
        return default

    def _set_g_str(self, key: str, val: str):
        try:
            prefs = self._get_global_prefs()
            if prefs is not None:
                prefs.edit().putString(key, str(val)).apply()
        except Exception:
            pass

    def _is_globally_dismissed(self) -> bool:
        if self._get_g_bool("sub_card_dismissed", False):
            return True
        try:
            if bool(self.plugin.get_setting("never_show_sub_prompt", False)):
                self._set_g_bool("sub_card_dismissed", True)
                return True
        except Exception:
            pass
        return False

    def _is_globally_subscribed(self) -> bool:
        if self._get_g_bool("sub_was_subscribed", False):
            return True
        try:
            if bool(self.plugin.get_setting("was_subscribed", False)):
                self._set_g_bool("sub_was_subscribed", True)
                return True
        except Exception:
            pass
        return False

    def on_load(self):
        self._stopped = False
        self._not_sub_verified = False
        self._recheck_on_resume = False
        self._load_remote_links_async()
        if not self._is_globally_dismissed() and not self._is_globally_subscribed():
            self._install_dialogs_hooks()
            self._check_initial_subscription_flow()

    def on_event(self, event_type):
        try:
            if self._stopped or not self._recheck_on_resume:
                return
            if self._is_globally_dismissed() or self._is_globally_subscribed():
                self._recheck_on_resume = False
                self._hide_hint_now()
                return
            name = str(event_type).upper()
            if name.endswith("START") or name.endswith("RESUME"):
                self._recheck_on_resume = False
                def _bg_check():
                    try:
                        if self._stopped:
                            return
                        if self.is_subscribed():
                            self._set_g_bool("sub_was_subscribed", True)
                            try:
                                self.plugin.set_setting("was_subscribed", True)
                            except Exception:
                                pass
                            self._not_sub_verified = False
                            self._hide_hint_now()
                    except Exception:
                        pass
                from client_utils import run_on_queue, EXTERNAL_NETWORK_QUEUE
                run_on_queue(_bg_check, EXTERNAL_NETWORK_QUEUE)
        except Exception:
            pass

    def on_unload(self):
        self._stopped = True
        self._unhook_dialogs()

    def is_allowed(self) -> bool:
        return True

    def _get_links(self) -> dict:
        import json
        raw = self._get_g_str("remote_links_cache", None)
        if not raw:
            raw = self.plugin.get_setting("remote_links_cache", None)
        if raw:
            try:
                data = json.loads(str(raw))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return self.DEFAULT_LINKS

    def _load_remote_links_async(self):
        def worker():
            try:
                if self._stopped:
                    return
                import time, urllib.request, json
                now = int(time.time())
                last_ts = self._get_g_long("remote_links_cache_ts", 0)
                if not last_ts:
                    last_ts = int(self.plugin.get_setting("remote_links_cache_ts", 0) or 0)
                cached = self._get_g_str("remote_links_cache", None) or self.plugin.get_setting("remote_links_cache", None)
                if now - last_ts < 21600 and cached:
                    cid = self._get_g_long("resolved_channel_id", 0) or int(self.plugin.get_setting("resolved_channel_id", 0) or 0)
                    if not cid:
                        links = self._get_links()
                        self._resolve_channel_in_telegram(links.get("channel_username", "MaxExteraPlugins"))
                    return
                req = urllib.request.Request(self.CONFIG_URL, headers={"User-Agent": "MaxExteraPlugins"})
                with urllib.request.urlopen(req, timeout=4) as resp:
                    if resp.status == 200 and not self._stopped:
                        data = json.loads(resp.read().decode("utf-8"))
                        if isinstance(data, dict):
                            raw_str = json.dumps(data)
                            self._set_g_str("remote_links_cache", raw_str)
                            self._set_g_long("remote_links_cache_ts", now)
                            try:
                                self.plugin.set_setting("remote_links_cache", raw_str)
                                self.plugin.set_setting("remote_links_cache_ts", now)
                            except Exception:
                                pass
                            self._resolve_channel_in_telegram(data.get("channel_username", "MaxExteraPlugins"))
            except Exception:
                pass
        from client_utils import run_on_queue, EXTERNAL_NETWORK_QUEUE
        run_on_queue(worker, EXTERNAL_NETWORK_QUEUE)

    def _open_url(self, url: str, view=None):
        try:
            from org.telegram.messenger.browser import Browser
            from org.telegram.messenger import ApplicationLoader
            from client_utils import get_last_fragment
            ctx = None
            if view is not None:
                ctx = view.getContext()
            if ctx is None:
                frag = get_last_fragment()
                if frag is not None:
                    ctx = frag.getParentActivity()
            if ctx is None:
                ctx = ApplicationLoader.applicationContext
            Browser.openUrl(ctx, url)
        except Exception:
            pass

    def _resolve_channel_in_telegram(self, username: str):
        try:
            from org.telegram.messenger import UserConfig, MessagesController
            from org.telegram.tgnet import TLRPC, ConnectionsManager
            from client_utils import RequestCallback
            clean_user = str(username or "").lstrip("@")
            if not clean_user:
                return
            acc = int(UserConfig.selectedAccount)
            mc = MessagesController.getInstance(acc)
            if not mc:
                return
            req = TLRPC.TL_contacts_resolveUsername()
            req.username = clean_user
            helper_ref = self
            def _on_resolved(response, error):
                try:
                    if helper_ref._stopped or error is not None or response is None:
                        return
                    chats = getattr(response, "chats", None)
                    if chats is not None and chats.size() > 0:
                        try:
                            MessagesController.getInstance(acc).putChats(chats, False)
                        except Exception:
                            pass
                        c = chats.get(0)
                        cid = int(getattr(c, "id", 0) or 0)
                        if cid > 0:
                            helper_ref._set_g_long("resolved_channel_id", cid)
                            try:
                                helper_ref.plugin.set_setting("resolved_channel_id", cid)
                            except Exception:
                                pass
                except Exception:
                    pass
            ConnectionsManager.getInstance(acc).sendRequest(req, RequestCallback(_on_resolved, acc))
        except Exception:
            pass

    def is_subscribed(self) -> bool:
        try:
            from org.telegram.messenger import UserConfig, MessagesController, MessagesStorage
            from java.lang import Long as JLong
            links = self._get_links()
            target = str(links.get("channel_username", "MaxExteraPlugins") or "MaxExteraPlugins").lower().lstrip("@")
            saved_cid = self._get_g_long("resolved_channel_id", 0) or int(self.plugin.get_setting("resolved_channel_id", 0) or 0)

            for acc in range(UserConfig.MAX_ACCOUNT_COUNT):
                try:
                    uconf = UserConfig.getInstance(acc)
                    if not uconf.isClientActivated():
                        continue

                    mc = MessagesController.getInstance(acc)
                    storage = MessagesStorage.getInstance(acc)

                    # 1. In-memory check by resolved_channel_id
                    if saved_cid and mc is not None:
                        try:
                            c = mc.getChat(JLong(saved_cid))
                            if c is not None:
                                left = bool(getattr(c, "left", True))
                                kicked = bool(getattr(c, "kicked", False))
                                if not left and not kicked:
                                    return True
                        except Exception:
                            pass

                    # 2. In-memory check by username
                    if mc is not None:
                        try:
                            chat = mc.getUserOrChat(target)
                            if chat is not None:
                                cid = int(getattr(chat, "id", 0) or 0)
                                if cid and not saved_cid:
                                    saved_cid = cid
                                    self._set_g_long("resolved_channel_id", cid)
                                    try:
                                        self.plugin.set_setting("resolved_channel_id", cid)
                                    except Exception:
                                        pass
                                left = bool(getattr(chat, "left", True))
                                kicked = bool(getattr(chat, "kicked", False))
                                if not left and not kicked:
                                    return True
                        except Exception:
                            pass

                    # 3. In-memory dialogs check
                    if mc is not None:
                        try:
                            dialog_lists = []
                            d_chan = getattr(mc, "dialogsChannelsOnly", None)
                            if d_chan is not None and d_chan.size() > 0:
                                dialog_lists.append(d_chan)
                            d_all = mc.getAllDialogs() if hasattr(mc, "getAllDialogs") else getattr(mc, "allDialogs", None)
                            if d_all is not None and d_all.size() > 0:
                                dialog_lists.append(d_all)

                            for d_list in dialog_lists:
                                limit = min(d_list.size(), 300)
                                for i in range(limit):
                                    d = d_list.get(i)
                                    did = getattr(d, "id", 0)
                                    if did < 0:
                                        cid = -did
                                        if saved_cid and cid == saved_cid:
                                            c = mc.getChat(JLong(cid))
                                            if c is not None:
                                                left = bool(getattr(c, "left", True))
                                                kicked = bool(getattr(c, "kicked", False))
                                                if not left and not kicked:
                                                    return True
                                        else:
                                            c = mc.getChat(JLong(cid))
                                            if c is not None:
                                                uname = str(getattr(c, "username", "") or "").lower()
                                                if uname == target:
                                                    if not saved_cid:
                                                        saved_cid = cid
                                                        self._set_g_long("resolved_channel_id", cid)
                                                        try:
                                                            self.plugin.set_setting("resolved_channel_id", cid)
                                                        except Exception:
                                                            pass
                                                    left = bool(getattr(c, "left", True))
                                                    kicked = bool(getattr(c, "kicked", False))
                                                    if not left and not kicked:
                                                        return True
                        except Exception:
                            pass

                    # 4. Storage check (SQLite on disk)
                    if storage is not None and saved_cid:
                        try:
                            if storage.containsLocalDialog(JLong(-saved_cid)):
                                c_sync = storage.getChatSync(JLong(saved_cid))
                                if c_sync is not None:
                                    left = bool(getattr(c_sync, "left", True))
                                    kicked = bool(getattr(c_sync, "kicked", False))
                                    if not left and not kicked:
                                        return True
                                else:
                                    return True
                        except Exception:
                            pass

                        try:
                            db = storage.getDatabase()
                            if db is not None:
                                cur = db.queryFinalized("SELECT did FROM dialogs WHERE did = ?", [JLong(-saved_cid)])
                                if cur is not None:
                                    has_row = bool(cur.next())
                                    cur.dispose()
                                    if has_row:
                                        return True
                        except Exception:
                            pass
                except Exception:
                    pass
        except Exception:
            pass
        return False

    def _build_author_items(self):
        from ui.settings import Header, Text
        links = self._get_links()
        buttons_config = links.get("buttons")

        author_items = []
        if isinstance(buttons_config, list):
            for btn in buttons_config:
                if not isinstance(btn, dict):
                    continue
                raw_url = btn.get("url")
                if isinstance(raw_url, dict):
                    keys = [
                        getattr(self.plugin, "id", None),
                        globals().get("__id__", None),
                        globals().get("__name__", None),
                        self.plugin.__class__.__name__
                    ]
                    keys += [k.lower() for k in keys if isinstance(k, str)]
                    resolved_url = ""
                    for k in keys:
                        if k and k in raw_url:
                            resolved_url = str(raw_url[k] or "").strip()
                            if resolved_url:
                                break
                    url = resolved_url
                elif isinstance(raw_url, str):
                    url = raw_url.strip()
                else:
                    url = ""

                if not url:
                    continue

                title_data = btn.get("title")
                if isinstance(title_data, dict):
                    title = title_data.get("ru" if self.is_ru() else "en") or title_data.get("en") or title_data.get("ru") or ""
                elif isinstance(title_data, str) and title_data:
                    title = title_data
                else:
                    title = btn.get("title_ru" if self.is_ru() else "title_en") or btn.get("title_ru") or btn.get("title_en") or ""

                if not title:
                    continue
                icon = str(btn.get("icon") or "msg_channel").strip()

                def make_click(u):
                    return lambda v=None: self._open_url(u, v)

                author_items.append(Text(text=title, icon=icon, on_click=make_click(url)))
        else:
            for k, text_key, icon_name in [
                ("channel_url", "settings_channel", "msg_channel"),
                ("bug_report_url", "settings_bug_report", "msg_help")
            ]:
                u = str(links.get(k) or "").strip()
                if u:
                    author_items.append(Text(text=self.tr(text_key), icon=icon_name, on_click=lambda v=None, target_u=u: self._open_url(target_u, v)))

        hdr = links.get("header") or "MaxExteraPlugins"
        if isinstance(hdr, dict):
            hdr_text = hdr.get("ru" if self.is_ru() else "en") or hdr.get("ru") or hdr.get("en") or "MaxExteraPlugins"
        else:
            hdr_text = str(hdr)
        return hdr_text, author_items

    def append_settings(self, original_items=None) -> list:
        from ui.settings import Header, Divider

        if original_items and any(getattr(x, "text", "") == "MaxExteraPlugins" for x in original_items if type(x).__name__ == "Header"):
            return original_items

        hdr_text, author_items = self._build_author_items()
        res = list(original_items) if original_items else []
        if author_items:
            if res and type(res[-1]).__name__ != "Divider":
                res.append(Divider())
            res.append(Header(text=hdr_text))
            res.extend(author_items)
        return res

    def prepend_settings(self, original_items=None) -> list:
        return self.append_settings(original_items)

    def _is_main_dialogs_screen(self, fragment) -> bool:
        try:
            if fragment is None:
                return False
            if str(fragment.getClass().getName()) != "org.telegram.ui.DialogsActivity":
                return False
            from hook_utils import get_private_field
            try:
                fid = get_private_field(fragment, "folderId")
                if fid is not None and int(fid) != 0:
                    return False
            except Exception:
                pass
            try:
                only_sel = get_private_field(fragment, "onlySelect")
                if bool(only_sel):
                    return False
            except Exception:
                pass
            return True
        except Exception:
            return False

    def _get_current_dialogs_fragment(self):
        try:
            from java import jclass
            LaunchActivity = jclass("org.telegram.ui.LaunchActivity")
            if hasattr(LaunchActivity, "getLastFragmentIncludeMainTabs"):
                f = LaunchActivity.getLastFragmentIncludeMainTabs()
                if f is not None and self._is_main_dialogs_screen(f):
                    return f
        except Exception:
            pass
        try:
            from client_utils import get_last_fragment
            f = get_last_fragment()
            if f is not None and self._is_main_dialogs_screen(f):
                return f
        except Exception:
            pass
        return None

    def _install_dialogs_hooks(self):
        if self._dialogs_hooks:
            return
        try:
            from hook_utils import find_class
            from base_plugin import MethodHook
            hook_all = getattr(self.plugin, "hook_all_methods", None)
            if hook_all is None:
                return
            dialogs_clazz = find_class("org.telegram.ui.DialogsActivity")
            if dialogs_clazz is None:
                return
            helper_ref = self

            class _MepDialogsHook(MethodHook):
                def after_hooked_method(self, param):
                    try:
                        if helper_ref._stopped or not helper_ref._not_sub_verified:
                            return
                        if helper_ref._is_globally_dismissed() or helper_ref._is_globally_subscribed():
                            helper_ref._hide_hint_on_fragment(param.thisObject)
                            return
                        helper_ref._show_hint_on_fragment(param.thisObject)
                    except Exception:
                        pass

            h_cls = _MepDialogsHook()
            for mname in ("onResume", "onBecomeFullyVisible"):
                try:
                    uh = hook_all(dialogs_clazz, mname, h_cls)
                    if uh is not None:
                        if isinstance(uh, (list, tuple, set)):
                            self._dialogs_hooks.extend([h for h in uh if h is not None])
                        else:
                            self._dialogs_hooks.append(uh)
                except Exception:
                    pass
        except Exception:
            pass

    def _unhook_dialogs(self):
        unhook = getattr(self.plugin, "unhook_method", None)
        if unhook is not None:
            for h in self._dialogs_hooks:
                try:
                    unhook(h)
                except Exception:
                    pass
        self._dialogs_hooks = []

    def _dismiss_hint_forever(self, top_panel, cell):
        self._set_g_bool("sub_card_dismissed", True)
        self._not_sub_verified = False
        self._recheck_on_resume = False
        self._unhook_dialogs()
        try:
            from android.view import View
            if top_panel is not None and cell is not None:
                if hasattr(top_panel, "setViewVisible"):
                    top_panel.setViewVisible(cell, False)
                else:
                    cell.setVisibility(View.GONE)
        except Exception:
            pass

    def _hide_hint_on_fragment(self, fragment):
        try:
            if fragment is None:
                return
            from hook_utils import get_private_field
            from android.view import View
            top_panel = get_private_field(fragment, "topPanelLayout")
            if top_panel is None:
                return
            cell = top_panel.findViewWithTag(self.HINT_TAG)
            if cell is not None:
                if hasattr(top_panel, "setViewVisible"):
                    top_panel.setViewVisible(cell, False)
                else:
                    cell.setVisibility(View.GONE)
        except Exception:
            pass

    def _hide_hint_now(self):
        def _ui():
            try:
                self._hide_hint_on_fragment(self._get_current_dialogs_fragment())
            except Exception:
                pass
        try:
            from android_utils import run_on_ui_thread
            run_on_ui_thread(_ui)
        except Exception:
            pass

    def _show_hint_on_fragment(self, fragment):
        try:
            if self._stopped or not self._is_main_dialogs_screen(fragment):
                return
            if self._is_globally_dismissed() or self._is_globally_subscribed():
                self._hide_hint_on_fragment(fragment)
                return
            from hook_utils import get_private_field
            from android.view import View
            top_panel = get_private_field(fragment, "topPanelLayout")
            if top_panel is None:
                return

            cell = None
            try:
                cell = top_panel.findViewWithTag(self.HINT_TAG)
            except Exception:
                cell = None

            if cell is not None:
                try:
                    if cell.getVisibility() == View.VISIBLE:
                        return
                except Exception:
                    pass

            if cell is None:
                from hook_utils import find_class
                from android_utils import OnClickListener
                hint_cls = find_class("org.telegram.ui.Cells.DialogsHintCell")
                if hint_cls is None:
                    return
                ctx = top_panel.getContext()
                if ctx is None:
                    return
                cell = hint_cls(ctx)
                try:
                    cell.setTag(self.HINT_TAG)
                except Exception:
                    pass
                try:
                    from org.telegram.ui.ActionBar import Theme
                    cell.setBackground(Theme.getSelectorDrawable(False))
                except Exception:
                    pass
                top_panel.addView(cell)

            title = self.tr("hint_title")
            sub = self.tr("hint_subtitle")
            try:
                cell.setText(title, sub, False, False)
            except Exception:
                try:
                    cell.setText(title, sub)
                except Exception:
                    pass

            from android_utils import OnClickListener
            links = self._get_links()
            url = str(links.get("channel_url") or "https://t.me/MaxExteraPlugins")

            def _on_click(v):
                self._recheck_on_resume = True
                self._open_url(url, v)

            def _on_close(v):
                self._dismiss_hint_forever(top_panel, cell)

            cell.setOnClickListener(OnClickListener(_on_click))
            try:
                cell.setOnCloseListener(OnClickListener(_on_close))
            except Exception:
                pass
            try:
                cell.updateColors()
            except Exception:
                pass
            try:
                if hasattr(top_panel, "setViewVisible"):
                    top_panel.setViewVisible(cell, True)
                else:
                    cell.setVisibility(View.VISIBLE)
            except Exception:
                pass
        except Exception:
            pass

    def _check_initial_subscription_flow(self):
        def flow():
            try:
                if self._stopped or self._is_globally_dismissed() or self._is_globally_subscribed():
                    return
                if self.is_subscribed():
                    self._set_g_bool("sub_was_subscribed", True)
                    try:
                        self.plugin.set_setting("was_subscribed", True)
                    except Exception:
                        pass
                    self._unhook_dialogs()
                    return
                if self._stopped or self._is_globally_dismissed():
                    return
                self._not_sub_verified = True
                def _ui():
                    try:
                        if self._stopped or self._is_globally_dismissed() or self._is_globally_subscribed():
                            return
                        frag = self._get_current_dialogs_fragment()
                        if frag is not None:
                            self._show_hint_on_fragment(frag)
                    except Exception:
                        pass
                from android_utils import run_on_ui_thread
                run_on_ui_thread(_ui)
            except Exception:
                pass
        from client_utils import run_on_queue, EXTERNAL_NETWORK_QUEUE
        run_on_queue(flow, EXTERNAL_NETWORK_QUEUE, 1500)



class PluginExportPlugin(BasePlugin):

    def on_app_event(self, event_type):
        if hasattr(self, "_author_helper"):
            self._author_helper.on_event(event_type)

    def on_plugin_load(self):
        self._unloaded = False
        self._exporting = threading.Lock()
        self._author_helper = AuthorChannelHelper(self, icon_sticker="MaxExteraPluginsStickers/12")
        self._author_helper.on_load()

    def on_plugin_unload(self):
        self._unloaded = True
        if hasattr(self, "_author_helper"):
            self._author_helper.on_unload()

    def create_settings(self):
        try:
            items = self._inner_create_settings()
        except Exception:
            items = []
        if hasattr(self, '_author_helper'):
            return self._author_helper.append_settings(items)
        return items

    def _inner_create_settings(self):
        return [
            Header(text="Caption"),
            Switch(
                key="include_caption",
                text="Add caption",
                default=True,
                subtext="Attach metadata as a caption.",
                icon="msg_edit",
            ),
            Switch(
                key="show_name",
                text="Plugin name",
                default=True,
                icon="msg_openprofile",
            ),
            Switch(
                key="show_version",
                text="Plugin version",
                default=True,
                icon="msg_info",
            ),
            Switch(
                key="show_desc",
                text="Plugin description",
                default=True,
                icon="msg_log",
            ),
            Switch(
                key="show_author",
                text="Plugin author",
                default=True,
                icon="msg_contacts",
            ),
            Divider(),
            Header(text="Export"),
            Text(
                text="Export to Saved Messages",
                icon="msg_saved",
                on_click=lambda v: self._export_to_saved(),
            ),
            Text(
                text="Export to Another Chat",
                icon="msg_forward",
                on_click=lambda v: self._open_chat_picker(),
            ),
        ]

    def _open_chat_picker(self):
        plugin_ref = self

        def _do_open():
            try:
                fragment = get_last_fragment()
                if not fragment:
                    BulletinHelper.show_error("No active fragment.")
                    return

                DialogsActivity = jclass("org.telegram.ui.DialogsActivity")
                DelegateInterface = jclass(
                    "org.telegram.ui.DialogsActivity$DialogsActivityDelegate"
                )

                class ChatPickerDelegate(dynamic_proxy(DelegateInterface)):
                    def __init__(self):
                        super().__init__()

                    def didSelectDialogs(self, frag, dids, message, param,
                                         notify, scheduleDate, scheduleRepeatPeriod,
                                         topicsFragment):
                        try:
                            if dids is None or dids.size() == 0:
                                return False

                            first = dids.get(0)
                            if hasattr(first, "dialogId"):
                                peer_id = int(first.dialogId)
                                topic_id = int(first.topicId) if hasattr(first, "topicId") else 0
                            else:
                                peer_id = int(first)
                                topic_id = 0

                            account = get_selected_account()
                            reply_msg = _build_topic_reply(peer_id, topic_id, account)

                            if topicsFragment is not None:
                                try:
                                    topicsFragment.removeSelfFromStack()
                                except Exception:
                                    pass
                            try:
                                frag.removeSelfFromStack()
                            except Exception:
                                pass

                            plugin_ref._start_export(peer_id, reply_msg, account)
                        except Exception:
                            pass
                        return True

                    def canSelectStories(self):
                        return False

                    def didSelectStories(self, frag):
                        return False

                args = Bundle()
                args.putBoolean("onlySelect", True)
                args.putInt("dialogsType", 3)
                args.putBoolean("canSelectTopics", True)
                args.putString("selectAlertString", "Send plugins to %1$s?")
                args.putString("selectAlertStringGroup", "Send plugins to %1$s?")

                dialogs_fragment = DialogsActivity(args)
                dialogs_fragment.setDelegate(ChatPickerDelegate())
                fragment.presentFragment(dialogs_fragment)

            except Exception as e:
                BulletinHelper.show_error(f"Failed to open picker: {e}")

        run_on_ui_thread(_do_open)

    def _export_to_saved(self):
        account = get_selected_account()
        user_cfg = get_user_config()
        current_user = user_cfg.getCurrentUser()
        if not current_user:
            run_on_ui_thread(
                lambda: BulletinHelper.show_error("Cannot determine current user.")
            )
            return
        self._start_export(current_user.id, None, account)

    def _start_export(self, peer_id, reply_msg, account=None):
        if account is None:
            account = get_selected_account()
        lock = getattr(self, "_exporting", None)
        if lock is None:
            self._exporting = threading.Lock()
            lock = self._exporting
        if not lock.acquire(blocking=False):
            run_on_ui_thread(
                lambda: BulletinHelper.show_info("Export is already in progress.")
            )
            return
        t = threading.Thread(
            target=self._do_export,
            args=(peer_id, reply_msg, account),
            daemon=True,
        )
        t.start()

    def _send_one_document(self, peer_id, send_path, caption, reply_msg, account):
        if reply_msg is not None:
            try:
                send_document(
                    peer_id, send_path, caption=caption,
                    replyToMsg=reply_msg, replyToTopMsg=reply_msg,
                    account=account,
                )
                return
            except TypeError:
                pass
            try:
                send_document(
                    peer_id, send_path, caption=caption,
                    replyToMsg=reply_msg, replyToTopMsg=reply_msg,
                )
                return
            except Exception:
                send_document(
                    peer_id, send_path, caption=caption,
                    replyToMsg=reply_msg,
                )
        else:
            try:
                send_document(peer_id, send_path, caption=caption, account=account)
            except TypeError:
                send_document(peer_id, send_path, caption=caption)

    def _cleanup_old_cache(self, share_cache_dir):
        try:
            for entry in os.listdir(share_cache_dir):
                full = os.path.join(share_cache_dir, entry)
                if os.path.isfile(full):
                    try:
                        delete_file(full)
                    except Exception:
                        pass
        except Exception:
            pass

    def _do_export(self, peer_id, reply_msg, account):
        try:
            plugins_dir = get_plugins_dir()
            plugin_files = _collect_plugin_files(plugins_dir)

            if not plugin_files:
                run_on_ui_thread(
                    lambda: BulletinHelper.show_error("No plugin files found.")
                )
                return

            include_caption = self.get_setting("include_caption", True)
            show_name = self.get_setting("show_name", True)
            show_version = self.get_setting("show_version", True)
            show_desc = self.get_setting("show_desc", True)
            show_author = self.get_setting("show_author", True)

            share_cache_dir = os.path.join(get_cache_dir(), "plugin_share")
            ensure_dir_exists(share_cache_dir)
            self._cleanup_old_cache(share_cache_dir)

            sent_count = 0
            for source_path in plugin_files:
                if getattr(self, "_unloaded", False):
                    return
                file_name = os.path.basename(source_path)
                send_path, _ = _prepare_share_file(source_path, share_cache_dir)

                caption = ""
                if include_caption:
                    meta = _parse_plugin_meta(source_path)
                    caption = _build_caption(
                        meta, file_name,
                        show_name, show_version,
                        show_desc, show_author,
                    )

                try:
                    self._send_one_document(peer_id, send_path, caption, reply_msg, account)
                    sent_count += 1
                    time.sleep(0.5)
                except Exception:
                    pass

            if getattr(self, "_unloaded", False):
                return
            total = sent_count
            run_on_ui_thread(
                lambda: BulletinHelper.show_success(f"Sent {total} plugin(s) ✓")
            )

        except Exception as e:
            err = str(e)
            run_on_ui_thread(
                lambda: BulletinHelper.show_error(f"Export failed: {err}")
            )
        finally:
            try:
                self._exporting.release()
            except Exception:
                pass
