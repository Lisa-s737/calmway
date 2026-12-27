import os
import sys
import flet as ft
import storage
from ui import Navigator


async def main(page: ft.Page):
    directory = os.getenv('FLET_APP_STORAGE_DATA')
    if not directory and (sys.platform == 'android' or os.getenv('ANDROID_ARGUMENT')):
        directory = await ft.StoragePaths().get_application_documents_directory()
        if not directory:
            raise RuntimeError('Android application storage unavailable.')
    if directory:
        storage.configure_storage(directory)
    storage.ensure_dirs()
    app = Navigator(page)
    app.mount()


if __name__ == '__main__':
    ft.run(main)
