-- Create dedicated PostgreSQL database named `scraper`
SELECT 'CREATE DATABASE scraper'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'scraper')\gexec
