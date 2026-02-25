"""
Test settings — inherits everything from main settings but uses SQLite.
Usage: python manage.py test store --settings=checkout_project.test_settings
"""
from .settings import *  # noqa: F401,F403

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': ':memory:',
    }
}
