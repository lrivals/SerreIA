#!/bin/sh
# PNG icons of the PWA (docs/18 U6) from public/icons/*.svg, with ImageMagick. The PNG files are
# committed: to run again only when the SVG change.
set -eu
cd "$(dirname "$0")/../public/icons"
png() { convert -background none -density 400 "$1" -resize "$2x$2" -strip "PNG32:$3"; }
png icone.svg 192 pwa-192.png
png icone.svg 512 pwa-512.png
png icone-maskable.svg 512 pwa-maskable-512.png
png icone-maskable.svg 180 apple-touch-icon.png
