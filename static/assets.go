// Package static embeds the browser assets shipped with the factory portal.
package static

import "embed"

//go:embed index.html app.js styles.css cloud-ru-logo.svg manrope.ttf vinzavod-logo.svg
var Files embed.FS
