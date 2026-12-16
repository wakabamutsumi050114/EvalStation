# Only parse the generated scalar. No config code is evaluated.
key_value=""
while IFS= read -r entry || [[ -n "$entry" ]]; do
  entry="${entry%$'\r'}"
  if [[ "$entry" =~ ^export[[:space:]]+OPENSANDBOX_SERVER_API_KEY=([A-Za-z0-9_-]{20,128})$ ]]; then
    [[ -z "$key_value" ]] || exit 15
    key_value="${BASH_REMATCH[1]}"
  fi
done < "$KEY_FILE"
[[ -n "$key_value" ]] || exit 15
export OPENSANDBOX_SERVER_API_KEY="$key_value"
export OPEN_SANDBOX_API_KEY="$key_value"
unset key_value entry
