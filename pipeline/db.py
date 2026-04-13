import psycopg2
from pipeline.config.settings import DATABASE_URL


def get_connection():
    return psycopg2.connect(DATABASE_URL)
