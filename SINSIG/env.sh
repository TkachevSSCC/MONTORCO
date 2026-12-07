# Загрузите в текущий Bash-сеанс: source SINSIG/env.sh
export EVENTS_API='http://84.237.50.138:8967/api/v1'
export KEYCLOAK_URL='https://fwsigma.nsu.ru/keycloak'
export REALM='sigma'
export USER_CLIENT_ID='sigma-frontend'
export REDIRECT_URI='http://localhost:3000/callback'
export TOKEN_URL="$KEYCLOAK_URL/realms/$REALM/protocol/openid-connect/token"
# Новый Events API принимает запросы без Authorization.
export SIGMA_NO_AUTH='1'
