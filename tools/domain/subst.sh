#!/bin/sh
# Kustomize exec transformer: replaces the example.com placeholder with the real
# homelab domain in every rendered resource (ResourceList JSON on stdin -> stdout).
#
# Why: the repo stores example.com so the real domain isn't in git. Argo CD's
# repo-server mounts the domain from the cluster-only Secret argocd/homelab-domain
# at /etc/homelab-domain/domain. Local builds and CI set HOMELAB_DOMAIN_FILE.
#
# Fails loudly if the domain is missing, so an unconfigured cluster can't render
# example.com hostnames into live ingresses.
set -eu

file="${HOMELAB_DOMAIN_FILE:-/etc/homelab-domain/domain}"
[ -r "$file" ] || { echo "homelab domain file not readable: $file" >&2; exit 1; }
domain=$(sed -n '1{s/[[:space:]]//g;p;}' "$file")
[ -n "$domain" ] || { echo "homelab domain file is empty: $file" >&2; exit 1; }

# Escape the characters that are special in the sed replacement.
esc=$(printf '%s' "$domain" | sed 's/[\/&]/\\&/g')
sed "s/example\\.com/$esc/g"
