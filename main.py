import html
import json
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path
from typing import Dict, List, Optional

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaDocument,
    InputMediaPhoto,
    Message,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)


class Stage(Enum):
    NONE = auto()
    COLLECTING = auto()
    DELIVERY = auto()


@dataclass
class PhotoItem:
    file_id: str
    is_doc: bool = False
    caption: Optional[str] = None


@dataclass
class UserOrder:
    user_id: int
    username: Optional[str] = None
    first_name: Optional[str] = None
    stage: Stage = Stage.COLLECTING
    photos: List[PhotoItem] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    delivery_method: str = ""


BOT_TOKEN = ""
GROUP_CHAT_ID = 0

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".heic", ".tif", ".tiff"}

KB_FINISH = InlineKeyboardMarkup([
    [InlineKeyboardButton("✅ Всё загружено, перейти к получению", callback_data="finish")]
])

KB_DELIVERY = InlineKeyboardMarkup([
    [InlineKeyboardButton("🚇 Метро Бабушкинская (выход 5)", callback_data="deliv:babka")],
    [InlineKeyboardButton("🚚 Доставка к своему метро", callback_data="deliv:metro")],
])

orders: Dict[int, UserOrder] = {}
group_to_user: Dict[int, int] = {}
user_to_group: Dict[int, int] = {}


def get_mention(user=None, uid: int = 0, username: Optional[str] = None, first_name: Optional[str] = None) -> str:
    if user:
        username, first_name, uid = user.username, user.first_name, user.id
    if username:
        return f"@{username}"
    return f'<a href="tg://user?id={uid}">{html.escape(first_name or "Клиент")}</a>'


def is_image_doc(msg: Message) -> bool:
    doc = msg.document
    if not doc:
        return False
    if (doc.mime_type or "").startswith("image/"):
        return True
    return Path(doc.file_name or "").suffix.lower() in IMAGE_EXTS


async def handle_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not msg or not msg.reply_to_message:
        return

    uid = group_to_user.get(msg.reply_to_message.message_id)
    if not uid:
        return

    hint = "\n<i>💡 Вы можете ответить на сообщение админа просто написав в бота</i>"
    quote = f"\n<blockquote>{html.escape(msg.text or msg.caption)}</blockquote>" if (msg.text or msg.caption) else ""
    caption = f"<b>Новое сообщение от админа!</b>{quote}{hint}"

    if msg.text:
        await context.bot.send_message(uid, caption, parse_mode=ParseMode.HTML)
        await msg.reply_text("✅ Ответ отправлен покупателю!")
    elif msg.photo:
        await context.bot.send_photo(uid, msg.photo[-1].file_id, caption=caption, parse_mode=ParseMode.HTML)
        await msg.reply_text("✅ Ответ с картинкой отправлен покупателю!")
    elif is_image_doc(msg):
        await context.bot.send_document(uid, msg.document.file_id, caption=caption, parse_mode=ParseMode.HTML)
        await msg.reply_text("✅ Ответ с картинкой отправлен покупателю!")


async def handle_private(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    cid = msg.chat_id
    text = msg.text.strip() if msg.text else None
    order = orders.get(cid)

    if not order or order.stage == Stage.NONE:
        await relay_to_admins(msg, cid, text, context)
        return

    if order.stage == Stage.COLLECTING:
        if msg.photo:
            order.photos.append(PhotoItem(msg.photo[-1].file_id, False, msg.caption))
        elif is_image_doc(msg):
            order.photos.append(PhotoItem(msg.document.file_id, True, msg.caption))
        elif text:
            order.notes.append(text)
        else:
            return

        total = len(order.photos) + len(order.notes)
        await context.bot.send_message(
            cid,
            f"Принято! (Загружено элементов: {total}). Пришлите еще фото/файл/текст или нажмите кнопку ниже:",
            reply_markup=KB_FINISH,
        )

    elif order.stage == Stage.DELIVERY:
        await msg.reply_text("Пожалуйста, выберите способ получения кнопкой выше 👆")


async def relay_to_admins(msg: Message, cid: int, text: Optional[str], context: ContextTypes.DEFAULT_TYPE):
    reply_id = user_to_group.get(cid)
    if not reply_id:
        await msg.reply_text("Не понял команду. Посмотри /menu, там список всех команд.")
        return

    link = get_mention(user=msg.from_user, uid=cid)
    sent = None

    if text:
        body = f"<b>💬 Сообщение от клиента ({link}):</b>\n<blockquote>{html.escape(text)}</blockquote>"
        sent = await context.bot.send_message(GROUP_CHAT_ID, body, parse_mode=ParseMode.HTML, reply_to_message_id=reply_id)
    elif msg.photo or is_image_doc(msg):
        quote = f":</b>\n<blockquote>{html.escape(msg.caption)}</blockquote>" if msg.caption else "</b>"
        cap = f"<b>📷 Фото от клиента ({link}){quote}"
        if msg.photo:
            sent = await context.bot.send_photo(GROUP_CHAT_ID, msg.photo[-1].file_id, caption=cap, parse_mode=ParseMode.HTML, reply_to_message_id=reply_id)
        else:
            sent = await context.bot.send_document(GROUP_CHAT_ID, msg.document.file_id, caption=cap, parse_mode=ParseMode.HTML, reply_to_message_id=reply_id)

    if sent:
        group_to_user[sent.message_id] = cid
        await msg.reply_text("Сообщение отправлено администратору!")


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cq = update.callback_query
    await cq.answer()

    cid = cq.message.chat_id if cq.message else cq.from_user.id
    order = orders.get(cid)
    data = cq.data or ""
    if not order:
        return

    if data == "finish" and order.stage == Stage.COLLECTING:
        if not order.photos and not order.notes:
            await cq.message.reply_text("Вы ничего не отправили! Пришлите хотя бы одну картинку или описание.")
            return
        order.stage = Stage.DELIVERY
        await cq.message.reply_text(
            "Чтобы забрать значки, нужно будет приехать к метро Бабушкинская (выход 5), "
            "либо вы можете заказать доставку к своему метро.\n\nВыберите удобный вариант:",
            reply_markup=KB_DELIVERY,
        )

    elif data in ("deliv:babka", "deliv:metro") and order.stage == Stage.DELIVERY:
        is_metro = data == "deliv:metro"
        order.delivery_method = "Доставка к своему метро" if is_metro else "Метро Бабушкинская, выход 5"
        await finish_order(cid, order, is_metro, context)


async def finish_order(cid: int, order: UserOrder, is_metro: bool, context: ContextTypes.DEFAULT_TYPE):
    link = get_mention(uid=order.user_id, username=order.username, first_name=order.first_name)
    lines = [
        "🆕 <b>Новый заказ!</b>",
        f"👤 <b>Заказчик:</b> {link}",
        f"📍 <b>Получение:</b> {html.escape(order.delivery_method)}",
    ]
    if order.notes:
        lines.append("\n📝 <b>Текст от заказчика:</b>")
        lines.extend(f"<blockquote>{html.escape(n)}</blockquote>" for n in order.notes)
    lines.append("\n💡 <i>Чтобы ответить клиенту, ответьте на ЛЮБОЕ сообщение заказа ниже!</i>")

    sent = await context.bot.send_message(GROUP_CHAT_ID, "\n".join(lines), parse_mode=ParseMode.HTML)
    group_to_user[sent.message_id] = order.user_id
    user_to_group[order.user_id] = sent.message_id

    for is_doc, cls in ((False, InputMediaPhoto), (True, InputMediaDocument)):
        items = [p for p in order.photos if p.is_doc == is_doc]
        for i in range(0, len(items), 10):
            group = [
                cls(p.file_id, caption=f"<blockquote>{html.escape(p.caption)}</blockquote>" if p.caption else None, parse_mode=ParseMode.HTML)
                for p in items[i:i + 10]
            ]
            for m in await context.bot.send_media_group(GROUP_CHAT_ID, group, reply_to_message_id=sent.message_id):
                group_to_user[m.message_id] = order.user_id

    if is_metro:
        reply_text = (
            "Спасибо! Ваш заказ оформлен.\n"
            "Владелец напишет Вам по поводу доставки как сможет, и вы договоритесь о встрече и оплате."
        )
    else:
        reply_text = "Спасибо! Ваш заказ оформлен и отправлен админу. Он напишет Вам как оплатить и когда можно будет забрать заказ у м. Бабушкинская."

    await context.bot.send_message(cid, reply_text)
    orders.pop(cid, None)


async def cmd_start(update: Update, _: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Привет! Это бот для заказа значков магазина @moscow_pins.\nНапиши /menu, чтобы увидеть все команды.")


async def cmd_menu(update: Update, _: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Список доступных команд:\n\n"
        "/start — Приветствие\n"
        "/menu — Список всех команд и их описание\n"
        "/rules — Правила заказа значков\n"
        "/how — Инструкция по оформлению заказа\n"
        "/order — Оформление заказа"
    )


async def cmd_rules(update: Update, _: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Запрещено присылать картинки, содержащие:\n\n"
        " ✰ Символику, запрещенную в РФ или разжигающую ненависть;\n"
        " ✶ Эротический характер;\n"
        " ✰ Фотографию непубличного человека/людей;\n"
        " ✶  Чрезмерную жестокость."
    )


async def cmd_how(update: Update, _: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "✮⋆˙ Пишите количество желаемых значков с нужным количеством картинок, "
        "под каждой картинкой пишете размер и плёнку для значка. "
        "Админ напишет Вам как оплатить и когда доставит ๋࣭ ⭑"
    )


async def cmd_order(update: Update, _: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    orders[update.effective_chat.id] = UserOrder(u.id, u.username, u.first_name)
    await update.message.reply_text(
        "Пришлите картинки (как фото или как файлы) к вашим значкам, их размер и плёнки в описании.\n"
        "Когда закончите отправку всех файлов, нажмите кнопку «Всё загружено»."
    )


def main():
    global BOT_TOKEN, GROUP_CHAT_ID

    cfg = Path(__file__).with_name("appsettings.json")
    if cfg.exists():
        data = json.loads(cfg.read_text(encoding="utf-8"))
        BOT_TOKEN = data.get("BotToken", "")
        GROUP_CHAT_ID = int(data.get("GroupChatId", 0))

    if not BOT_TOKEN or "ВСТАВЬ" in BOT_TOKEN:
        return

    app = Application.builder().token(BOT_TOKEN).build()

    for cmd, fn in (("start", cmd_start), ("menu", cmd_menu), ("rules", cmd_rules), ("how", cmd_how), ("order", cmd_order)):
        app.add_handler(CommandHandler(cmd, fn))

    app.add_handler(CallbackQueryHandler(handle_callback))
    group_filter = filters.Chat(GROUP_CHAT_ID) if GROUP_CHAT_ID else filters.ChatType.GROUPS
    app.add_handler(MessageHandler(group_filter & ~filters.COMMAND, handle_group))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, handle_private))

    async def post_init(application: Application):
        await application.bot.set_my_commands([
            BotCommand("order", "Оформить заказ на значки"),
            BotCommand("menu", "Все команды бота"),
            BotCommand("rules", "Правила заказа"),
            BotCommand("how", "Инструкция по оформлению"),
            BotCommand("start", "Перезапустить бота"),
        ])

    app.post_init = post_init
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()