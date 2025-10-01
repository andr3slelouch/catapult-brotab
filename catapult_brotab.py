# Catapult Brotab Plugin
#
# Description: Allows you to search, activate, and close browser tabs
#              using the 'brotab' command-line tool.
# Version: 2.2 (CLI-based, added focus flag)

import subprocess
import logging
from functools import lru_cache

# --- Catapult API Imports ---
from catapult.api import Plugin, SearchResult

# --- Configuration ---
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


# --- Helper Class for Brotab Interaction ---
# This version uses the `brotab` command-line tool directly for reliability.

class BrotabClient:
    """A client to interact with the Brotab command-line tool."""

    def __init__(self):
        # We will populate this on the first run
        self._clients_info = {}

    def is_installed(self):
        """Checks if the 'brotab' command is available in the system PATH."""
        try:
            subprocess.run(['which', 'brotab'], check=True, capture_output=True)
            return True
        except (subprocess.CalledProcessError, FileNotFoundError):
            return False

    @lru_cache(maxsize=1)
    def _get_clients_info(self):
        """
        Gets browser information for each prefix (e.g., 'a' -> 'firefox').
        This is cached so it only runs once per Catapult session.
        """
        logger.info("Discovering brotab clients...")
        try:
            # Use `brotab clients` to get a list of active browser mediators.
            result = subprocess.check_output(['brotab', 'clients'], text=True)
            clients = {}
            for line in result.strip().splitlines():
                # Expecting output like "a. firefox" or "b. chrome"
                parts = line.split('.', 1)
                if len(parts) == 2:
                    prefix = parts[0].strip()
                    browser = parts[1].strip()
                    clients[prefix] = browser
            logger.info(f"Discovered clients: {clients}")
            self._clients_info = clients
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            logger.error(f"Failed to discover brotab clients using `brotab clients`: {e}")
            self._clients_info = {}
        return self._clients_info


    @lru_cache(maxsize=8)
    def list_tabs(self):
        """
        Lists all available tabs by calling `brotab list` directly.
        The result is cached per query session to make searching fast.
        """
        logger.info("Fetching tabs from brotab CLI...")
        # Ensure we have client info for icons before listing
        self._get_clients_info()

        try:
            result = subprocess.check_output(['brotab', 'list'], text=True)
            tabs = []
            for line in result.strip().splitlines():
                try:
                    prefix, title, url = line.split('\t', 2)
                    tabs.append({
                        "prefix": prefix,
                        "name": title,
                        "url": url,
                        "icon": self._get_browser_icon_from_prefix(prefix.split('.')[0])
                    })
                except ValueError:
                    logger.warning(f"Could not parse tab line: {line}")
            return tabs
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            logger.error(f"Failed to execute 'brotab list': {e}")
            return [] # Return empty list on error

    def search_tabs(self, query):
        """Returns a list of tabs filtered by the query string."""
        all_tabs = self.list_tabs()
        if not query:
            return all_tabs

        query = query.lower()
        filtered_tabs = [
            tab for tab in all_tabs
            if query in tab['name'].lower() or query in tab['url'].lower()
        ]
        return filtered_tabs

    def activate_tab(self, prefix):
        """Activates the tab with the specified prefix using `brotab activate`."""
        logger.info(f"Activating tab via CLI: {prefix}")
        # FIX: Add the --focused flag to ensure the browser window is brought to the front.
        subprocess.run(['brotab', 'activate', '--focused', prefix])

    def close_tab(self, prefix):
        """Closes the tab with the specified prefix using `brotab close`."""
        logger.info(f"Closing tab via CLI: {prefix}")
        subprocess.run(['brotab', 'close', prefix])

    def _get_browser_icon_from_prefix(self, prefix_char):
        """Returns a Freedesktop icon name based on the browser type."""
        browser_name = self._clients_info.get(prefix_char, '').lower()
        
        if "chrome" in browser_name:
            return "google-chrome"
        if "firefox" in browser_name:
            return "firefox"
        if "brave" in browser_name:
            return "brave-browser"
        if "chromium" in browser_name:
            return "chromium-browser"
        if "edge" in browser_name:
            return "microsoft-edge"
        
        return "web-browser" # Generic fallback icon


# --- Main Catapult Plugin Class ---

class BrotabPlugin(Plugin):

    title = "Brotab (CLI)"

    # --- User-configurable settings ---
    KEYWORD_SEARCH = "bt"
    KEYWORD_CLOSE = "btc"
    MAX_RESULTS = 25
    SHOW_URL = True

    def __init__(self):
        super().__init__()
        self.client = BrotabClient()

    def search(self, query):
        query = query.strip()

        if not self.client.is_installed():
            yield SearchResult(
                id="error:install-brotab",
                title="Brotab command not found!",
                description="Please install and configure brotab first.",
                icon="dialog-error",
                plugin=self,
                score=100,
                fuzzy=False,
                offset=0,
            )
            return

        # Determine mode (activate or close) and search term
        mode = None
        search_term = ""

        if query.lower().startswith(self.KEYWORD_CLOSE + " "):
            mode = "close"
            search_term = query[len(self.KEYWORD_CLOSE) + 1:]
        elif query.lower().startswith(self.KEYWORD_SEARCH + " "):
            mode = "activate"
            search_term = query[len(self.KEYWORD_SEARCH) + 1:]
        elif query.lower() == self.KEYWORD_SEARCH:
             mode = "activate"
             search_term = ""
        else:
            return # Not our query, do nothing

        try:
            # Clear the cache for the main list_tabs function on every new search
            # This ensures we always get fresh results from the command line.
            self.client.list_tabs.cache_clear()
            
            tabs = self.client.search_tabs(search_term)
            if not tabs and search_term:
                yield SearchResult(
                    id="info:no-results",
                    title="No tabs found matching your query",
                    description=f"Searched for: '{search_term}'",
                    icon="edit-find",
                    plugin=self, score=80, fuzzy=False, offset=0)
            
            for tab in tabs[:self.MAX_RESULTS]:
                description = tab["url"] if self.SHOW_URL else tab["name"]
                result_title = f"[Close Tab] {tab['name']}" if mode == 'close' else tab['name']

                yield SearchResult(
                    id=f"{mode}:{tab['prefix']}",
                    title=result_title,
                    description=description,
                    icon=tab['icon'],
                    plugin=self,
                    score=90,
                    fuzzy=False,
                    offset=0,
                )

        except Exception as e:
            logger.error(f"Failed to search brotab tabs: {e}", exc_info=True)
            yield SearchResult(
                id="error:runtime",
                title="Error running Brotab command",
                description="Check terminal output for errors.",
                icon="dialog-warning",
                plugin=self, score=100, fuzzy=False, offset=0)


    def launch(self, window, id):
        if id.startswith("error:") or id.startswith("info:"):
            return

        try:
            mode, prefix = id.split(":", 1)
            
            if mode == "activate":
                self.client.activate_tab(prefix)
            elif mode == "close":
                self.client.close_tab(prefix)

        except Exception as e:
            logger.error(f"Failed to execute brotab action for id '{id}': {e}", exc_info=True)

