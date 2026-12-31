"""Language for native setup. Standalone legacy commands retain their existing defaults."""
import os


def tr(en, de):
    return en if os.environ.get('CELESTIA_UI_LANGUAGE') == 'en' else de
