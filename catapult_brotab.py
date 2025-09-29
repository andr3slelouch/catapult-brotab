# Catapult Brotab Plugin
#
# Description: Allows you to search, activate, and close browser tabs
#              using the 'brotab' command-line tool.
# Version: 1.6

import subprocess
import logging
import asyncio
from functools import lru_cache

# --- Catapult API Imports ---
from catapult.api import Plugin, SearchResult, copy_text_to_clipboard

# --- Brotab Library Imports ---
# These must be installed via pip: pip install brotab memoization
try:
    from brotab.api import MultipleMediatorsAPI, SingleMediatorAPI
    from brotab.inout import get_mediator_ports, is_port_accepting_connections
    from string import ascii_lowercase
except ImportError:
    # This will be handled gracefully in the plugin's search method.
    pass

# --- Configuration ---
# Set up a logger for debugging
# You can view logs by running catapult from the terminal
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


# --- Helper Class for Brotab Interaction ---
# This logic is adapted from the original Ulauncher extension's client.

class BrotabClient:
    """A client to interact with the Brotab command-line tool and libraries."""

    def __init__(self):
        self._clients_info = {}

    def _ensure_event_loop(self):
        """
        Ensures an asyncio event loop is running.
        The brotab library uses asyncio, which isn't running by default
        in the Catapult plugin environment. This creates a new loop if one is closed.
        """
        try:
            loop = asyncio.get_running_loop()
            if loop.is_closed():
                asyncio.set_event_loop(asyncio.new_event_loop())
        except RuntimeError:  # 'RuntimeError: There is no current event loop...'
            asyncio.set_event_loop(asyncio.new_event_loop())

    def is_installed(self):
        """Checks if the 'brotab' command is available in the system PATH."""
        try:
            subprocess.run(['which', 'brotab'], check=True, capture_output=True)
            return True
        except (subprocess.CalledProcessError, FileNotFoundError):
            return False

    @lru_cache(maxsize=1)
    def _get_active_clients(self):
        """
        This is the sole source of truth for the client list.
        It's cached to avoid repeated discovery. Also populates clients_info.
        """
        self._ensure_event_loop()
        logger.info("Discovering active brotab clients...")
        ports = list(get_mediator_ports())
        hosts = ['localhost'] * len(ports)

        active_clients = [
            SingleMediatorAPI(prefix, host=host, port=port)
            for prefix, host, port in zip(ascii_lowercase, hosts, ports)
            if is_port_accepting_connections(port, host)
        ]

        self._clients_info = {client._prefix.replace(".", ""): client._browser for client in active_clients}
        logger.info(f"Found {len(active_clients)} clients.")
        return active_clients

    def _get_multi_api(self):
        """Creates a MultipleMediatorsAPI instance from the active clients."""
        return MultipleMediatorsAPI(self._get_active_clients())

    @lru_cache(maxsize=8)
    def list_tabs(self):
        """
        Lists all available tabs from all browsers and caches the result.
        """
        self._ensure_event_loop()
        logger.info("Fetching tabs from brotab...")

        active_clients = self._get_active_clients()
        if not active_clients:
            logger.warning("No active brotab mediators found.")
            return []

        api = MultipleMediatorsAPI(active_clients)
        tabs_raw = api.list_tabs([])

        tabs = []
        for tab_line in tabs_raw:
            try:
                prefix, title, url = tab_line.split('\t', 2)
                tabs.append({
                    "prefix": prefix,
                    "name": title,
                    "url": url,
                    "icon": self._get_browser_icon_from_prefix(prefix.split('.')[0])
                })
            except ValueError:
                logger.warning(f"Could not parse tab line: {tab_line}")
        return tabs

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
        """Activates the tab with the specified prefix."""
        self._ensure_event_loop()
        logger.info(f"Activating tab: {prefix}")

        active_clients = self._get_active_clients() # Get the cached list
        client_prefix_char = prefix.split('.')[0]

        target_client = None
        for client in active_clients:
            # FIX: The client's internal prefix has a trailing dot (e.g., 'a.'),
            # so we must add one to our character for the comparison to match.
            if client._prefix == client_prefix_char + '.':
                target_client = client
                break

        if target_client:
            target_client.activate_tab([prefix], focused=True)
        else:
            logger.error(f"Could not find a brotab client for prefix char '{client_prefix_char}'")

    def close_tab(self, prefix):
        """Closes the tab with the specified prefix."""
        self._ensure_event_loop()
        logger.info(f"Closing tab: {prefix}")
        api = self._get_multi_api()
        api.close_tab([prefix])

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

    title = "Brotab"

    # --- User-configurable settings ---
    KEYWORD_SEARCH = "bt"
    KEYWORD_CLOSE = "btc"
    MAX_RESULTS = 20
    SHOW_URL = True

    def __init__(self):
        super().__init__()
        self.client = BrotabClient()

    def search(self, query):
        query = query.strip()

        # First, check for dependencies
        try:
            SingleMediatorAPI
        except NameError:
            yield SearchResult(
                id="error:install-libs",
                title="Brotab libraries not found!",
                description="Please run: pip install brotab memoization",
                icon="dialog-error",
                plugin=self,
                score=100,
                fuzzy=False,
                offset=0,
            )
            return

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
        elif query.lower() == self.KEYWORD_SEARCH: # Show all tabs if only keyword is typed
            mode = "activate"
            search_term = ""
        else:
            return # Not our query, do nothing

        try:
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
                title="Error communicating with Brotab",
                description="Check if your browser and brotab mediators are running.",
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

