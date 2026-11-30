@echo off
REM Mantiene despierto el proyecto de Supabase.
REM
REM Sin tildes ni rayas largas a proposito: cmd.exe lee este archivo con la
REM pagina de codigos OEM, no en UTF-8, y un caracter de varios bytes dentro de
REM un REM le parte la linea y se la intenta ejecutar. Es la misma razon por la
REM que respaldar.cmd esta escrito asi.
REM
REM El plan gratuito PAUSA el proyecto tras una semana sin actividad. Cuando
REM pasa, la API de Render tampoco arranca, porque su script de arranque migra
REM al iniciar, y el sistema queda caido hasta que alguien lo note y lo
REM reactive a mano. Paso de verdad: Laura entro por ultima vez el 31/10, nadie
REM uso el sistema tres semanas y el 21/11 no se podia entrar.
REM
REM Y hay un efecto peor que la caida: con la base pausada pg_dump falla, asi
REM que los dias que el proyecto esta dormido tampoco hay respaldo. De los
REM respaldos del 18, 19 y 20 de noviembre no quedo ninguno por eso.
REM
REM Pega en /salud, que consulta la base para decir en que migracion va: eso
REM basta para reiniciar el contador de los siete dias. Cada tres dias deja
REM margen de sobra.
REM
REM Para programarlo, una sola vez, desde una consola de administrador y en una
REM sola linea:
REM
REM   schtasks /create /tn "VisaNow - mantener despierta" /tr "C:\Users\CamiloRv\Desktop\VisaNow_CRM\visanow\mantener_despierta.cmd" /sc daily /mo 3 /st 09:00
REM
REM Deja de hacer falta el dia que el sistema se use a diario, o cuando se pase
REM al VPS o a Supabase Pro.

set LOG=%~dp0..\99_Respaldos\despertar.log

for /f %%i in ('powershell -NoProfile -Command "try { (Invoke-WebRequest -Uri 'https://visanow-api.onrender.com/salud' -UseBasicParsing -TimeoutSec 180).StatusCode } catch { 0 }"') do set CODIGO=%%i

if "%CODIGO%"=="200" (
  echo [%DATE% %TIME%] despierta >> "%LOG%"
  exit /b 0
)

echo [%DATE% %TIME%] NO RESPONDIO ^(codigo %CODIGO%^) - revisar Supabase y Render >> "%LOG%"
exit /b 1
