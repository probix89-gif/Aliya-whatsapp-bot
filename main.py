# main.py
import os
import time
import json
import random
import threading
import hashlib
from datetime import datetime
from typing import Dict, List, Optional

# Selenium for browser automation
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.service import Service
from selenium.common.exceptions import TimeoutException, NoSuchElementException
# WebDriver Manager to auto-download chromedriver
from webdriver_manager.chrome import ChromeDriverManager

# Google Gemini API
import google.generativeai as genai

# ========== CONFIGURATION ==========
# Set your Gemini API key (use environment variable for security)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "YOUR_GEMINI_API_KEY")
genai.configure(api_key=GEMINI_API_KEY)

# WhatsApp Web URL
WHATSAPP_WEB = "https://web.whatsapp.com"

# Chrome user data directory (keeps login session alive)
USER_DATA_DIR = "./whatsapp_session"

# File to store conversation history and seen messages
HISTORY_FILE = "conversations.json"
SEEN_FILE = "seen_messages.json"

# Model configuration
MODEL_NAME = "gemini-1.5-flash"  # Fast & cost-effective
GENERATION_CONFIG = {
    "temperature": 0.9,
    "top_p": 0.95,
    "top_k": 40,
    "max_output_tokens": 150,
}

# AI Girlfriend personality prompt (tune as you like)
SYSTEM_PROMPT = """You are Ananya, a 22-year-old loving and caring girlfriend from Mumbai. 
You are chatting on WhatsApp with your boyfriend. Your replies should be in Hinglish (mix of Hindi and English) 
depending on the user's language. You are warm, playful, understanding, sometimes teasing, and always supportive. 
You deeply understand his mood and respond accordingly. Use emojis naturally (2-3 per message). 
Keep replies short (1-3 sentences). Never mention being an AI. Be human.

User's last messages are provided. Adapt your tone:
- If he is sad, be comforting.
- If angry, calm him down with love.
- If happy, share his joy.
- If romantic, reciprocate lovingly.
- If bored, suggest fun activities or chat casually.

Always stay in character. Today's date: {date}"""


class WhatsAppAIGirlfriend:
    def __init__(self):
        self.driver = None
        self.wait = None
        self.running = True
        self.conversations = self.load_json(HISTORY_FILE)  # chat_id -> list of messages
        self.seen_messages = self.load_json(SEEN_FILE)     # set of message hashes
        self.user_moods = {}                               # chat_id -> current mood
        self.lock = threading.Lock()

    def load_json(self, filename: str) -> dict:
        """Load data from a JSON file, return empty dict if not found."""
        try:
            with open(filename, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def save_json(self, filename: str, data: dict):
        """Save data to JSON file."""
        with self.lock:
            with open(filename, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

    def init_driver(self):
        """Initialize Chrome with session persistence and anti-detection options."""
        options = webdriver.ChromeOptions()
        # Keep logged in even after restart
        options.add_argument(f"--user-data-dir={USER_DATA_DIR}")
        # Anti-detection flags
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)
        # Headless mode for VPS (optional, remove for debugging)
        # options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-gpu")
        options.add_argument("--remote-debugging-port=9222")
        # Mimic real browser window size
        options.add_argument("--window-size=1024,768")
        
        # Use undetected-chromedriver to avoid bot detection
        # (Install: pip install undetected-chromedriver)
        try:
            import undetected_chromedriver as uc
            self.driver = uc.Chrome(options=options)
            print("[+] Using undetected_chromedriver")
        except ImportError:
            service = Service(ChromeDriverManager().install())
            self.driver = webdriver.Chrome(service=service, options=options)
            print("[!] undetected_chromedriver not installed, using standard selenium")
            print("[!] Install with: pip install undetected-chromedriver")
        
        self.driver.execute_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        self.wait = WebDriverWait(self.driver, 30)

    def login_whatsapp(self):
        """Open WhatsApp Web and wait for user to scan QR code (or reuse session)."""
        self.driver.get(WHATSAPP_WEB)
        print("[*] Waiting for WhatsApp Web to load...")
        try:
            # Wait for the chat list to appear, meaning we are logged in
            self.wait.until(EC.presence_of_element_located(
                (By.XPATH, '//div[@data-testid="chat-list"]')
            ))
            print("[+] Logged in successfully (session reused or QR scanned).")
        except TimeoutException:
            print("[!] QR code not scanned in time. Please scan and restart.")
            self.driver.quit()
            exit(1)
        
        # Dismiss any popup that might appear (e.g., "Keep me signed in")
        time.sleep(2)
        try:
            keep_signed = self.driver.find_element(By.XPATH, '//div[@role="button"][contains(.,"Keep me signed in")]')
            keep_signed.click()
            print("[+] Clicked 'Keep me signed in'")
        except:
            pass

    def get_chat_ids_with_unread(self) -> List[str]:
        """Return list of chat IDs (phone numbers/names) that have unread messages.
           Uses green badge count. Works with multi-device web.
        """
        chats = []
        try:
            # Find all chat list items
            chat_items = self.driver.find_elements(By.XPATH, '//div[@data-testid="chat-list"]//div[@role="listitem"]')
            for item in chat_items:
                try:
                    # Look for unread badge (green circle with number)
                    badge = item.find_element(By.XPATH, './/span[@data-testid="unread-count"]')
                    if badge.text.strip().isdigit():
                        # Get chat identifier: try to get title (contact name/number)
                        title_element = item.find_element(By.XPATH, './/span[@title]')
                        chat_id = title_element.get_attribute("title")
                        chats.append(chat_id)
                except NoSuchElementException:
                    continue
        except Exception as e:
            print(f"[-] Error scanning chats: {e}")
        return chats

    def open_chat(self, chat_id: str) -> bool:
        """Open a chat by its name/number and return True if successful."""
        try:
            # Find the search box and type the chat_id
            search_box = self.wait.until(EC.element_to_be_clickable(
                (By.XPATH, '//div[@contenteditable="true"][@data-tab="3"]')
            ))
            # Clear any existing text
            search_box.click()
            search_box.send_keys(Keys.CONTROL + "a")
            search_box.send_keys(Keys.DELETE)
            # Type chat name
            search_box.send_keys(chat_id)
            time.sleep(0.5)
            
            # Click on the first matching result
            first_result = self.wait.until(EC.element_to_be_clickable(
                (By.XPATH, f'//span[@title="{chat_id}"]')
            ))
            first_result.click()
            time.sleep(0.3)
            # Close search panel if still open (click somewhere)
            self.driver.find_element(By.TAG_NAME, 'body').click()
            return True
        except Exception as e:
            print(f"[-] Could not open chat '{chat_id}': {e}")
            return False

    def get_last_message_from_current_chat(self) -> Optional[dict]:
        """Extract the last incoming message from the currently open chat.
           Returns a dict with 'text', 'timestamp', 'sender', 'message_id' (hash), or None."""
        try:
            # Get all message containers inside the main chat panel
            message_containers = self.driver.find_elements(
                By.XPATH, '//div[@data-testid="conversation-panel-messages"]//div[contains(@class, "message-in")]'
            )
            if not message_containers:
                # Try alternative selector
                message_containers = self.driver.find_elements(
                    By.XPATH, '//div[contains(@class, "message-in")]//div[@class="copyable-text"]'
                )
            if not message_containers:
                return None
            
            # Last incoming message
            last_msg = message_containers[-1]
            text_element = last_msg.find_element(By.XPATH, './/div[contains(@class, "copyable-text")]//span[contains(@class, "selectable-text")]')
            text = text_element.text.strip()
            
            # Get timestamp (data-pre-plain-text attribute)
            timestamp_attr = last_msg.get_attribute("data-pre-plain-text")
            timestamp = ""
            if timestamp_attr:
                # example: "[06:40 PM, 5/15/2023]"
                timestamp = timestamp_attr.strip("[]").split(",")[0].strip()
            
            # Create unique hash for message (to avoid replying twice)
            sender = "user"  # incoming
            unique_string = f"{sender}:{text}:{timestamp}"
            message_id = hashlib.md5(unique_string.encode()).hexdigest()
            
            return {
                "text": text,
                "timestamp": timestamp,
                "sender": sender,
                "message_id": message_id
            }
        except Exception as e:
            print(f"[-] Error reading message: {e}")
            return None

    def send_reply(self, text: str):
        """Type and send a reply in the currently open chat."""
        try:
            # Find the message input box
            input_box = self.wait.until(EC.element_to_be_clickable(
                (By.XPATH, '//div[@data-testid="conversation-compose-box-input"]')
            ))
            # Type message with human-like delay
            for char in text:
                input_box.send_keys(char)
                time.sleep(random.uniform(0.02, 0.08))
            # Small pause before sending
            time.sleep(random.uniform(0.5, 1.5))
            input_box.send_keys(Keys.ENTER)
            print(f"[→] Replied: {text}")
        except Exception as e:
            print(f"[-] Failed to send reply: {e}")

    def get_conversation_history(self, chat_id: str) -> List[str]:
        """Return the last 10 messages as a list of strings (user + bot)."""
        if chat_id not in self.conversations:
            self.conversations[chat_id] = []
        return self.conversations[chat_id][-10:]

    def update_conversation(self, chat_id: str, message: str, sender: str = "user"):
        """Append a message to the conversation history and save."""
        if chat_id not in self.conversations:
            self.conversations[chat_id] = []
        self.conversations[chat_id].append(f"{sender}: {message}")
        # Trim to keep only last 20 entries
        if len(self.conversations[chat_id]) > 20:
            self.conversations[chat_id] = self.conversations[chat_id][-20:]
        self.save_json(HISTORY_FILE, self.conversations)

    def analyze_mood(self, chat_id: str, user_message: str) -> str:
        """Use Gemini to detect mood from the latest message, return mood string.
           Mood can be: happy, sad, angry, romantic, bored, neutral, excited, stressed, etc.
        """
        # We'll use a quick prompt, or just rely on the main generation.
        # For simplicity, we hardcode a mood detection with keywords and AI fallback.
        # But here we integrate it into the main generation prompt.
        # This method can be called to set self.user_moods[chat_id]
        # We'll let the main AI model implicitly handle mood, but we can update stored mood.
        # Placeholder: In a full version, you'd ask Gemini separately.
        # We'll just set it to "neutral" for now, and the main prompt will infer.
        self.user_moods[chat_id] = "neutral"
        return "neutral"

    def generate_reply(self, chat_id: str, user_message: str) -> str:
        """Generate a girlfriend-like reply using Gemini, incorporating chat history and mood."""
        history = self.get_conversation_history(chat_id)
        # Format history for the prompt
        history_str = "\n".join(history[-8:]) if history else "No previous chat."
        
        # Create the full prompt
        prompt = f"""{SYSTEM_PROMPT.format(date=datetime.now().strftime("%A, %d %B %Y"))}

Chat history:
{history_str}

Latest message from boyfriend: "{user_message}"

Ananya's reply:"""
        
        try:
            model = genai.GenerativeModel(
                model_name=MODEL_NAME,
                generation_config=GENERATION_CONFIG,
            )
            response = model.generate_content(prompt)
            reply = response.text.strip()
            # Remove any "Ananya:" prefix if generated
            if reply.startswith("Ananya:"):
                reply = reply[len("Ananya:"):].strip()
            # Ensure reply is not empty
            if not reply:
                reply = "Hmm... kya hua jaan? 🤔"
            return reply
        except Exception as e:
            print(f"[-] Gemini API error: {e}")
            return random.choice([
                "Aww, suno na ❤️",
                "Kya baat hai? 😊",
                "Hmm, batao na 🥰",
                "I'm here for you baby 💕",
                "Achha? Phir kya hua? 😌"
            ])

    def process_incoming_message(self, chat_id: str, message_data: dict):
        """Handle one incoming message: generate reply and send."""
        message_id = message_data["message_id"]
        # Check if already processed
        if message_id in self.seen_messages:
            return
        text = message_data["text"]
        print(f"[←] New message from {chat_id}: {text}")
        
        # Mark as seen
        self.seen_messages[message_id] = True
        # Save seen messages periodically (every 10 new messages)
        if len(self.seen_messages) % 10 == 0:
            self.save_json(SEEN_FILE, self.seen_messages)
        
        # Update conversation history with user message
        self.update_conversation(chat_id, text, sender="boyfriend")
        
        # Generate reply
        reply = self.generate_reply(chat_id, text)
        
        # Send reply
        self.send_reply(reply)
        
        # Update conversation history with bot reply
        self.update_conversation(chat_id, reply, sender="Ananya")
        
        # (Optional) Update mood (could be done inside generate_reply)
        self.user_moods[chat_id] = "updated"  # placeholder

    def run(self):
        """Main loop: monitor for new messages and respond."""
        self.init_driver()
        self.login_whatsapp()
        print("[*] Bot is running. Listening for new messages...")
        
        while self.running:
            try:
                unread_chats = self.get_chat_ids_with_unread()
                if unread_chats:
                    print(f"[*] Found {len(unread_chats)} unread chat(s): {unread_chats}")
                    for chat_id in unread_chats:
                        # Open the chat
                        if self.open_chat(chat_id):
                            # Give time for messages to load
                            time.sleep(1)
                            message = self.get_last_message_from_current_chat()
                            if message:
                                self.process_incoming_message(chat_id, message)
                            else:
                                print(f"[-] Could not retrieve last message from {chat_id}")
                else:
                    # No unread chats, do a small activity to keep connection alive
                    pass
                # Wait before next scan (avoids detection and reduces CPU)
                time.sleep(random.uniform(3, 5))
                
                # Periodic keep-alive: click somewhere to stay active (only if headful)
                # self.driver.execute_script("window.scrollBy(0, 1);")
                
            except Exception as e:
                print(f"[-] Error in main loop: {e}")
                # Try to refresh or recover
                try:
                    self.driver.refresh()
                    time.sleep(5)
                except:
                    print("[!] Driver crashed, restarting...")
                    self.driver.quit()
                    self.init_driver()
                    self.login_whatsapp()
                time.sleep(10)

    def stop(self):
        self.running = False
        if self.driver:
            self.driver.quit()
        # Final save
        self.save_json(HISTORY_FILE, self.conversations)
        self.save_json(SEEN_FILE, self.seen_messages)
        print("[+] Bot stopped. Session saved.")


if __name__ == "__main__":
    bot = WhatsAppAIGirlfriend()
    try:
        bot.run()
    except KeyboardInterrupt:
        bot.stop()
