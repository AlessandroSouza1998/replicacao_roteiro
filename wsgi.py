"""Ponto de entrada em produção (Render): gunicorn wsgi:app

IMPORTANTE: rode com 1 worker (--workers 1). Simulações, execuções e os grupos de replicação
automática vivem na memória do processo; vários workers duplicariam a replicação automática.
"""
from app import app, iniciar

iniciar()
