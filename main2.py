import asyncio
import os
import time
import shutil
import traceback
from datetime import datetime
from pathlib import Path

from aiogram import Bot, Dispatcher, Router, F
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message, CallbackQuery,
    LabeledPrice, PreCheckoutQuery, ContentType, SuccessfulPayment
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from tripo3d import TripoClient, TaskStatus
import yadisk
import aiohttp
from aiohttp import ClientTimeout, ClientSession
from dotenv import load_dotenv

# Загрузка keys.env
load_dotenv("keys.env")

# ==================== КОНФИГ ====================
BOT_TOKEN = os.getenv("BOT_TOKEN")
TRIPO_API_KEY = os.getenv("TRIPO_API_KEY")
YANDEX_TOKEN = os.getenv("YANDEX_TOKEN")
PROVIDER_TOKEN = os.getenv("PROVIDER_TOKEN")

PRICE_RUB = 199
PRICE_KOP = PRICE_RUB * 100

print("🔍 ДИАГНОСТИКА:")
print("BOT_TOKEN:", "✓" if BOT_TOKEN else "✗")
print("keys.env существует?", os.path.exists("keys.env"))

if not all([BOT_TOKEN, TRIPO_API_KEY, YANDEX_TOKEN, PROVIDER_TOKEN]):
    raise RuntimeError("❌ Проверьте keys.env! Все токены обязательны.")

bot = Bot(token=BOT_TOKEN)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)
router = Router()
dp.include_router(router)

y = yadisk.YaDisk(token=YANDEX_TOKEN)
if not y.check_token():
    raise RuntimeError("❌ Неверный токен Яндекс.Диска")

# Папки
Path("temp_photos").mkdir(exist_ok=True)
Path("temp_models").mkdir(exist_ok=True)

print("✅ Все токены загружены. Бот готов!")

# ==================== ФУНКЦИЯ С РЕТРАЯМИ ====================
async def safe_download(url: str, filepath: Path, max_retries: int = 3) -> bool:
    for attempt in range(max_retries):
        try:
            timeout_minutes = [3, 8, 15]
            timeout_seconds = timeout_minutes[attempt] * 60
            timeout = ClientTimeout(total=timeout_seconds)
            
            print(f"📥 Попытка {attempt+1}/{max_retries} ({timeout_minutes[attempt]} мин)")
            
            async with ClientSession(timeout=timeout) as session:
                async with session.get(url) as resp:
                    resp.raise_for_status()
                    content = await resp.read()
                    
                    filepath.parent.mkdir(parents=True, exist_ok=True)
                    with open(filepath, "wb") as f:
                        f.write(content)
                    
                    size_mb = filepath.stat().st_size / (1024 * 1024)
                    print(f"✅ УСПЕХ! {size_mb:.1f} MB")
                    return True
                    
        except Exception as e:
            print(f"❌ Попытка {attempt+1}: {str(e)[:100]}")
            if attempt < max_retries - 1:
                await asyncio.sleep((attempt + 1) * 30)
    
    return False

# ==================== СОСТОЯНИЯ ====================
class GenForm(StatesGroup):
    waiting_prompt_or_photo = State()
    waiting_payment_confirm = State()

# ==================== МЕНЮ КНОПОК ====================
def get_main_menu():
    """Постоянное меню с инструкцией и очисткой"""
    kb = InlineKeyboardBuilder()
    kb.button(text="📝 Текст → 3D", callback_data="gen_text")
    kb.button(text="🖼️ Фото → 3D", callback_data="gen_photo")
    kb.button(text="📖 Инструкция", callback_data="help")
    kb.button(text="🧹 Очистить чат", callback_data="clear_chat")
    kb.adjust(2)
    return kb.as_markup()

# ==================== ХЕНДЛЕРЫ ====================
@router.message(CommandStart())
async def start(message: Message):
    await message.answer(
        "🤖 <b>3D Генератор за 199₽</b>\n\n"
        "Выбери способ или <b>Инструкция</b>:",
        reply_markup=get_main_menu(),
        parse_mode="HTML"
    )

@router.callback_query(F.data.in_({"gen_text", "gen_photo"}))
async def choose_type(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.edit_text("⏳ Подготовка...")
    
    if call.data == "gen_text":
        await state.set_state(GenForm.waiting_prompt_or_photo)
        await call.message.edit_text(
            "✍️ Напиши подробное описание модели <b>(лучше на английском)</b>:\n\n"
            "💡 Пример: <i>A cute red fox sitting on grass with detailed fur</i>",
            parse_mode="HTML"
        )
    else:
        await state.set_state(GenForm.waiting_prompt_or_photo)
        await call.message.edit_text("🖼️ Пришли фото объекта (хорошее качество)")
    await call.answer()

@router.callback_query(F.data == "help")
async def show_help(call: CallbackQuery):
    help_text = """
📖 <b>ИНСТРУКЦИЯ ПО ИСПОЛЬЗОВАНИЮ</b>

💳 <b>Шаг 1:</b> Оплати 199₽
⏳ <b>Шаг 2:</b> Жди 1-15 мин
📥 <b>Шаг 3:</b> Скачай GLB файл

🔹 <b>GLB поддерживает:</b>
   • Blender • Unity • Unreal
   • Sketchfab • 3D принтеры
   • AR/VR приложения

💡 <b>Советы:</b>
• Английский промпт = лучше результат
• Фото: четкое, один объект, белый фон
• Сложные модели = до 15 мин

<b>Готов? Нажми "Текст → 3D" или "Фото → 3D"!</b>
    """
    kb = InlineKeyboardBuilder()
    kb.button(text="📝 Текст → 3D", callback_data="gen_text")
    kb.button(text="🖼️ Фото → 3D", callback_data="gen_photo")
    kb.adjust(2)
    await call.message.edit_text(help_text, reply_markup=kb.as_markup(), parse_mode="HTML")
    await call.answer("Инструкция")

@router.callback_query(F.data == "clear_chat")
async def clear_chat(call: CallbackQuery):
    """ОЧИСТКА ВСЕЙ ИСТОРИИ + возврат в меню"""
    await call.message.delete()
    
    # Отправляем главное меню заново
    await call.message.answer(
        "🧹 <b>Чат очищен!</b>\n\n"
        "Начни заново:",
        reply_markup=get_main_menu(),
        parse_mode="HTML"
    )
    await call.answer("Чат очищен!")

@router.message(GenForm.waiting_prompt_or_photo)
async def process_input(message: Message, state: FSMContext):
    await state.update_data(user_id=message.from_user.id)

    if message.content_type == ContentType.TEXT:
        prompt = message.text.strip()
        if len(prompt) < 5:
            await message.answer("❌ Слишком короткое описание!")
            return
        await state.update_data(prompt=prompt, input_type="text")
        preview = prompt[:80] + "..." if len(prompt) > 80 else prompt

    elif message.content_type == ContentType.PHOTO:
        photo = message.photo[-1]
        file = await bot.get_file(photo.file_id)
        file_path = f"temp_photos/{message.from_user.id}_{int(time.time())}.jpg"
        await bot.download_file(file.file_path, file_path)
        await state.update_data(photo_path=file_path, input_type="photo")
        preview = "Фото загружено ✅"
    else:
        await message.answer("❌ Только текст или фото!")
        return

    kb = InlineKeyboardBuilder()
    kb.button(text=f"💳 Оплатить {PRICE_RUB} ₽", callback_data="pay_now")
    kb.button(text="❌ Отмена", callback_data="cancel")
    kb.adjust(1)

    input_type = "📝 Текст" if message.content_type == ContentType.TEXT else "🖼️ Фото"
    await message.answer(
        f"✅ Готов к генерации!\n\n"
        f"{input_type}\n"
        f"<b>{preview}</b>\n\n"
        f"💰 <b>{PRICE_RUB} ₽</b>\n"
        f"<i>⏱️ Макс. 15 мин</i>",
        reply_markup=kb.as_markup(),
        parse_mode="HTML"
    )
    await state.set_state(GenForm.waiting_payment_confirm)

@router.callback_query(F.data == "pay_now")
async def send_invoice(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    title = "🎨 Генерация 3D-модели Tripo3D"
    desc = (data.get('prompt', '')[:100] + '...' if data.get('input_type') == 'text' 
            else 'Фото → 3D модель')

    prices = [LabeledPrice(label="Генерация 3D модели", amount=PRICE_KOP)]

    await bot.send_invoice(
        chat_id=call.message.chat.id,
        title=title,
        description=desc,
        payload=f"gen_3d|{data.get('user_id', call.from_user.id)}",
        provider_token=PROVIDER_TOKEN,
        currency="RUB",
        prices=prices,
        need_name=False,
        need_phone_number=False,
        need_email=False,
        need_shipping_address=False,
    )
    await call.answer("💳 Счет отправлен!")

@router.pre_checkout_query()
async def pre_checkout_handler(pre_checkout: PreCheckoutQuery):
    await bot.answer_pre_checkout_query(pre_checkout.id, ok=True)

@router.message(F.successful_payment)
async def handle_successful_payment(message: Message, state: FSMContext):
    global start_time
    start_time = time.time()
    
    await message.answer("💳 Оплата прошла! Генерирую модель… ⏳ (макс. 15 мин)")

    data = await state.get_data()
    user_id = message.from_user.id

    try:
        async with TripoClient(api_key=TRIPO_API_KEY) as client:
            # Создаем задачу
            if data.get("input_type") == "text":
                task_id = await client.text_to_model(
                    prompt=data["prompt"],
                    texture=True
                )
                print(f"📝 Text task: {task_id}")
            else:
                task_id = await client.image_to_model(
                    image=data["photo_path"]
                )
                print(f"🖼️ Image task: {task_id}")

            await message.answer("✅ Задача создана! Жду результат… ⏳")

            # Ждем завершения
            task = await client.wait_for_task(task_id)
            print(f"✅ Task status: {task.status}")

            if task.status != TaskStatus.SUCCESS:
                await message.answer(f"❌ Ошибка Tripo3D: {task.status}\n{task.error or 'Нет деталей'}")
                return

            await message.answer("🎨 Модель готова! Скачиваю… (15мин макс таймаут)")

            # Создаем папку
            local_dir = Path(f"temp_models/{user_id}")
            local_dir.mkdir(parents=True, exist_ok=True)

            # 🔥 СВЕРХНАДЕЖНОЕ СКАЧИВАНИЕ
            glb_url = task.output.model
            glb_path = local_dir / f"model_{int(time.time())}.glb"
            
            success = await safe_download(str(glb_url), glb_path)
            if not success:
                await message.answer("❌ Не удалось скачать (все 15 мин исчерпаны)")
                shutil.rmtree(local_dir, ignore_errors=True)
                return
            
            # Проверяем размер
            size_mb = glb_path.stat().st_size / (1024 * 1024)
            if size_mb < 0.01:
                await message.answer("❌ Модель слишком маленькая!")
                shutil.rmtree(local_dir, ignore_errors=True)
                return
            
            local_glb = glb_path

            # Яндекс.Диск
            await message.answer(f"☁️ Загружаю {size_mb:.1f}MB на Яндекс.Диск…")
            
            disk_folder = f"/3d_bot_models/{user_id}"
            if not y.exists(disk_folder):
                y.mkdir(disk_folder)

            disk_filename = f"model_{datetime.now().strftime('%Y%m%d_%H%M%S')}.glb"
            disk_path = f"{disk_folder}/{disk_filename}"
            
            y.upload(str(local_glb), disk_path, overwrite=True)
            y.publish(disk_path)
            meta = y.get_meta(disk_path)
            public_url = meta.public_url

            total_time = int(time.time() - start_time)
            await message.answer(
                f"🎉 <b>МОДЕЛЬ ГОТОВА!</b> ({total_time}s)\n\n"
                f"📥 <a href='{public_url}'>Скачать GLB ({size_mb:.1f} MB)</a>\n\n"
                f"🔗 Постоянная ссылка\n"
                f"📱 Blender • Unity • 3D принтеры\n\n"
                f"{get_main_menu()}",
                parse_mode="HTML",
                reply_markup=get_main_menu(),
                disable_web_page_preview=True
            )

            # Очистка
            shutil.rmtree(local_dir, ignore_errors=True)
            if "photo_path" in data:
                Path(data["photo_path"]).unlink(missing_ok=True)

    except Exception as e:
        total_time = int(time.time() - start_time)
        print("🚨 ПОЛНАЯ ОШИБКА (за {}s):".format(total_time))
        print(traceback.format_exc())
        await message.answer(
            f"❌ Ошибка за {total_time}s: {str(e)[:300]}\n\n"
            f"{get_main_menu()}",
            reply_markup=get_main_menu()
        )
    
    finally:
        await state.clear()

@router.callback_query(F.data == "cancel")
async def cancel(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.edit_text(
        "❌ Отменено\n\n"
        "Начни заново:",
        reply_markup=get_main_menu()
    )

# ==================== ЗАПУСК ====================
async def main():
    print("🤖 Запуск бота с ОЧИСТКОЙ ЧАТА...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    start_time = 0
    asyncio.run(main())
