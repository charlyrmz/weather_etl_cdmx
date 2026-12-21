#!/usr/bin/env bash
# deploy_window.sh - evita actualizar el job cerca de la corrida horaria (minuto 17).
# Se carga con `source` (no se ejecuta directamente).
#
# Ventana segura: del minuto 20 al 04 de la hora siguiente. Cierra en el 05 porque, en el
# peor caso (actualizar, dos intentos de prueba de 3 min y restaurar), se termina antes
# del 17; abre en el 20 porque una corrida normal tarda menos de 1 min.

WINDOW_CLOSES=5
WINDOW_OPENS=20

# Imprime cuantos segundos faltan para poder actualizar (0 si ya se puede).
# 10#: sin esto, bash lee 08 y 09 como numeros octales invalidos.
seconds_until_window() {
  local minute=$((10#$1)) second=$((10#$2))
  if ((minute >= WINDOW_CLOSES && minute < WINDOW_OPENS)); then
    echo $(((WINDOW_OPENS - minute) * 60 - second))
  else
    echo 0
  fi
}

# El minuto es el mismo en UTC (Actions) y en la Ciudad de Mexico: el desfase son horas
# completas.
wait_for_window() {
  local minute second pending
  read -r minute second <<<"$(date '+%M %S')"
  pending="$(seconds_until_window "$minute" "$second")"
  if ((pending > 0)); then
    echo "   minuto $minute: se espera $pending s para no coincidir con la corrida del minuto 17"
    sleep "$pending"
  fi
}
