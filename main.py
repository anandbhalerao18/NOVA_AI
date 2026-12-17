import os
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"

import sys, json, time, shutil, random, datetime, tempfile, webbrowser
from pathlib import Path
from urllib.parse import quote_plus, urlparse
from urllib.request import urlopen

import pygame
import pyttsx3
import edge_tts
import wikipedia
import speech_recognition as sr
from dotenv import load_dotenv
from google import genai
from google.genai import types

# keep files next to this script, wherever we run it from
BASE = Path(__file__).parent
CONFIG_FILE = BASE / "config.json"
DATA_FILE = BASE / "data.json"

DEFAULT_CONFIG = {
    "name": "Nova",
    "city": "Pune",
    "language": "english",
    "email": "your_email@example.com",
    "voices": {"english": "en-IN-NeerjaNeural",
               "hindi": "hi-IN-SwaraNeural",
               "marathi": "mr-IN-AarohiNeural"},
    "routine_sites": ["https://github.com", "https://mail.google.com"],
}
CODES = {"english": "en-IN", "hindi": "hi-IN", "marathi": "mr-IN"}
STOP_WORDS = ["stop", "exit", "quit", "स्टॉप", "बंद", "बंद करो", "बंद करा", "थांब"]
YES_WORDS = ["yes", "yeah", "haan", "हाँ", "हां", "हो", "होय"]


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")


# user settings win over the defaults
config = {**DEFAULT_CONFIG, **read_json(CONFIG_FILE, {})}
if not CONFIG_FILE.exists():
    write_json(CONFIG_FILE, config)

data = read_json(DATA_FILE, {"memory": [], "reminders": [], "history": []})

TEXT_MODE = "--text" in sys.argv
current_language = config["language"]
running = True
private = False
reset_chat = False
chat = None

wikipedia.wikipedia.API_URL = "https://en.wikipedia.org/w/api.php"
wikipedia.wikipedia.USER_AGENT = f"NovaAI/1.0 (student project; {config['email']})"

load_dotenv(BASE / ".env")
pygame.mixer.init()
recognizer = sr.Recognizer()
recognizer.pause_threshold = 0.8


def save():
    write_json(DATA_FILE, data)


def log(action):
    # so we can answer "what did you do today?"
    data["history"].append({"time": f"{datetime.datetime.now():%Y-%m-%d %H:%M}", "action": action})
    data["history"] = data["history"][-200:]
    save()


# ---------- voice ----------

def say(text):
    text = text.replace("*", "").replace("#", "")
    print(f"{config['name']}: {text}")
    fd, path = tempfile.mkstemp(suffix=".mp3")
    os.close(fd)
    try:
        edge_tts.Communicate(text, config["voices"][current_language]).save_sync(path)
        pygame.mixer.music.load(path)
        pygame.mixer.music.play()
        while pygame.mixer.music.get_busy():
            pygame.time.wait(100)
        pygame.mixer.music.unload()
    except Exception:
        # no internet? use the built-in windows voice
        engine = pyttsx3.init()
        engine.say(text)
        engine.runAndWait()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def listen():
    if TEXT_MODE:
        return input("You: ")
    try:
        with sr.Microphone() as source:
            print(f"Listening... ({current_language})")
            audio = recognizer.listen(source, timeout=5, phrase_time_limit=10)
        query = recognizer.recognize_google(audio, language=CODES[current_language])
        print(f"You said: {query}")
        return query
    except (sr.WaitTimeoutError, sr.UnknownValueError):
        return ""
    except sr.RequestError as e:
        print(f"Speech error: {e}")
        time.sleep(2)
        return ""


def confirm(question):
    # anything risky needs a clear yes
    say(f"{question} Say yes or no.")
    words = listen().lower().replace(".", "").split()
    return any(word in YES_WORDS for word in words)


def detect_language(text):
    # rough guess for typed text
    if not any("\u0900" <= ch <= "\u097f" for ch in text):
        return "english"
    marathi = ["आहे", "काय", "मला", "सांग", "आणि", "कसे", "ळ"]
    return "marathi" if any(w in text for w in marathi) else "hindi"


# ---------- tools ----------

def get_date_and_time() -> str:
    """Get the current local date and time."""
    return f"{datetime.datetime.now():%d %B %Y, %I:%M %p}"


def get_weather(city: str = "") -> str:
    """Get today's weather.

    Args:
        city: City name in English. Empty means the user's own city.
    """
    try:
        name = quote_plus(city or config["city"])
        with urlopen(f"https://geocoding-api.open-meteo.com/v1/search?count=1&name={name}", timeout=10) as res:
            place = json.load(res)["results"][0]
        url = (f"https://api.open-meteo.com/v1/forecast?latitude={place['latitude']}"
               f"&longitude={place['longitude']}&current=temperature_2m"
               "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max"
               "&timezone=auto&forecast_days=1")
        with urlopen(url, timeout=10) as res:
            report = json.load(res)
        log(f"Checked weather for {place['name']}")
        return json.dumps({"city": place["name"], "now": report["current"], "today": report["daily"]})
    except Exception as e:
        return f"Weather failed: {e}"


def search_wikipedia(topic: str) -> str:
    """Look up a person, place or topic.

    Args:
        topic: What to search, in English.
    """
    try:
        page = wikipedia.page(wikipedia.search(topic)[0], auto_suggest=False)
        print(f"\n{page.title}\n{page.summary}\n{page.url}\n")
        log(f"Searched Wikipedia for {topic}")
        return page.summary[:1500]
    except Exception as e:
        return f"Wikipedia failed: {e}"


def open_website(url: str) -> str:
    """Open a website.

    Args:
        url: Full https address.
    """
    if not url.startswith("https://"):
        return "Only https sites are allowed"
    trusted = ["youtube.com", "google.com", "github.com"]
    host = urlparse(url).hostname or ""
    if not any(host == t or host.endswith("." + t) for t in trusted):
        if not confirm(f"Open {host}?"):
            return "User said no"
    webbrowser.open(url)
    log(f"Opened {url}")
    return "Opened"


def open_app(app: str) -> str:
    """Open a desktop app.

    Args:
        app: One of vscode, notepad or calculator.
    """
    paths = {"vscode": shutil.which("code"), "notepad": "notepad.exe", "calculator": "calc.exe"}
    path = paths.get(app.lower())
    if not path:
        return "App not available"
    os.startfile(path)
    log(f"Opened {app}")
    return f"Opened {app}"


def play_music(song: str = "") -> str:
    """Play or search music.

    Args:
        song: Song or mood. Empty for any local song.
    """
    songs = list((Path.home() / "Music").glob("*.mp3"))
    if not song and songs:
        choice = random.choice(songs)
        os.startfile(choice)
        log(f"Played {choice.stem}")
        return f"Playing {choice.stem}"
    webbrowser.open(f"https://www.youtube.com/results?search_query={quote_plus(song or 'music')}")
    log(f"Searched music: {song or 'music'}")
    return "Opened YouTube results, user has to pick a video"


def set_reminder(message: str, minutes: float) -> str:
    """Set a reminder.

    Args:
        message: What to remind about.
        minutes: Minutes from now.
    """
    if minutes <= 0:
        return "Time must be in the future"
    data["reminders"].append({"message": message, "due": time.time() + minutes * 60})
    log(f"Reminder set: {message}")
    return "Reminder saved"


def list_reminders() -> str:
    """List pending reminders."""
    items = [f"{r['message']} at {datetime.datetime.fromtimestamp(r['due']):%d %b %I:%M %p}"
             for r in data["reminders"]]
    return "; ".join(items) or "No reminders"


def cancel_reminder(keyword: str = "") -> str:
    """Cancel or undo a reminder.

    Args:
        keyword: Word from the reminder. Empty means the latest one.
    """
    matches = [r for r in data["reminders"] if keyword.lower() in r["message"].lower()]
    if not matches:
        return "No matching reminder"
    if not confirm(f"Cancel reminder: {matches[-1]['message']}?"):
        return "Kept it"
    data["reminders"].remove(matches[-1])
    log(f"Reminder cancelled: {matches[-1]['message']}")
    return "Cancelled"


def remember(fact: str) -> str:
    """Save a fact, only when the user asks you to remember it.

    Args:
        fact: The fact to save.
    """
    data["memory"].append(fact)
    log("Saved a memory")
    return "Saved"


def list_memory() -> str:
    """Show everything remembered about the user."""
    return "; ".join(data["memory"]) or "Nothing saved"


def forget(keyword: str = "") -> str:
    """Delete a saved memory.

    Args:
        keyword: Word from the memory. Empty means the latest one.
    """
    global reset_chat
    matches = [m for m in data["memory"] if keyword.lower() in m.lower()]
    if not matches:
        return "No matching memory"
    if not confirm(f"Delete this memory: {matches[-1]}?"):
        return "Kept it"
    data["memory"].remove(matches[-1])
    reset_chat = True  # so the chat history forgets it too
    log("Deleted a memory")
    return "Deleted"


def get_history() -> str:
    """Tell what actions were done today."""
    today = f"{datetime.date.today():%Y-%m-%d}"
    items = [f"{h['time'][11:]} {h['action']}" for h in data["history"] if h["time"].startswith(today)]
    return "; ".join(items[-10:]) or "Nothing yet today"


def start_my_day() -> str:
    """Run the morning routine."""
    summary = f"{get_date_and_time()}. {get_weather()}. Reminders: {list_reminders()}"
    if confirm("Open your routine websites?"):
        for site in config["routine_sites"]:
            webbrowser.open(site)
    log("Ran morning routine")
    return summary


def set_language(language: str) -> str:
    """Change the spoken language.

    Args:
        language: english, hindi or marathi.
    """
    global current_language
    if language.lower() not in CODES:
        return "Language not supported"
    current_language = language.lower()
    return f"Now reply in {current_language}"


def go_private() -> str:
    """Stop listening until the user presses Enter."""
    global private
    private = True
    return "Tell the user to press Enter to resume"


def stop_nova() -> str:
    """Close the program, only when the user clearly asks."""
    global running
    running = False
    return "Say a short goodbye"


TOOLS = [get_date_and_time, get_weather, search_wikipedia, open_website, open_app,
         play_music, set_reminder, list_reminders, cancel_reminder, remember,
         list_memory, forget, get_history, start_my_day, set_language,
         go_private, stop_nova]


# ---------- brain ----------

client = None


def new_chat():
    # fails quietly so offline commands still work
    global client
    try:
        client = client or genai.Client()  # must stay alive or the chat dies
        return client.chats.create(
            model="gemini-3.5-flash-lite",
            config=types.GenerateContentConfig(
                system_instruction=(
                    f"You are {config['name']}, a helpful voice assistant. Use tools when needed. "
                    "Never claim an action unless a tool did it. Reply in 2-3 short plain sentences "
                    f"in the current language. Saved facts: {list_memory()}"),
                tools=TOOLS))
    except Exception as e:
        print(f"AI is offline: {e}")
        return None


def offline_command(command):
    # basics that don't need the AI at all
    if command in ["time", "what is the time", "what's the time"]:
        say(f"It is {datetime.datetime.now():%I:%M %p}")
    elif command in ["date", "what is the date", "what is today's date"]:
        say(f"Today is {datetime.date.today():%d %B %Y}")
    elif command in ["open vs code", "open vscode", "open notepad", "open calculator"]:
        say(open_app(command.replace("open ", "").replace(" ", "")))
    elif command in ["go private", "privacy mode"]:
        go_private()
    elif command in STOP_WORDS:
        stop_nova()
        say("Goodbye")
    else:
        return False
    return True


def ask_ai(command):
    global chat, reset_chat
    chat = chat or new_chat()
    if not chat:
        say("AI is not available. Basic commands still work.")
        return
    try:
        say(chat.send_message(f"[Current language: {current_language}] {command}").text or "Done")
    except Exception as e:
        print(f"AI error: {e}")
        say("I have hit the free limit" if "429" in str(e) else "I could not reach my AI brain")
    if reset_chat:
        chat, reset_chat = None, False


def check_reminders():
    due = [r for r in data["reminders"] if r["due"] <= time.time()]
    for r in due:
        say(f"Reminder: {r['message']}")
        data["reminders"].remove(r)
        log(f"Reminded: {r['message']}")


def main():
    global current_language, private
    if not TEXT_MODE:
        with sr.Microphone() as source:
            print("Calibrating, stay quiet...")
            recognizer.adjust_for_ambient_noise(source, duration=1.5)
    say(f"Hello, I am {config['name']}")

    while running:
        check_reminders()
        query = listen().strip()
        if not query:
            continue
        if TEXT_MODE:
            current_language = detect_language(query)

        # name is optional, so just trim it off
        command = query.lower()
        for wake in ["innova", config["name"].lower(), "नोवा"]:  # mic often hears "innova"
            command = command.removeprefix(wake)
        command = command.strip(" ,.!?।")

        if not command:
            say("Yes?")
        elif not offline_command(command):
            ask_ai(command)

        if private:
            input("Private mode. Mic is off, press Enter to resume...")
            private = False


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nNova stopped")