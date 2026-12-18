ZAYNX DOWNLOADS — guía de despliegue (Render, plan gratis)

PROTOTIPO FUNCIONAL, no listo para producción sensible sin revisión.

1) GitHub: crea un repo nuevo (ej. zaynx-downloads) y sube TODO:
   server.py, Dockerfile, render.yaml, README.txt,
   uploads/files/.gitkeep, uploads/images/.gitkeep,
   public/index.html   (importante: public/index.html con código)
2) Render: New + -> Web Service -> elige el repo -> instancia Free.
3) Espera a Live. Tu dirección: https://zaynx-downloads-xxxx.onrender.com
4) Primera vez: entra a la página -> botón "Admin" o /admin ->
   crea tu usuario administrador (contraseña mínimo 8 caracteres).
   Solo existe UN administrador en esta versión.
5) Desde /admin: crea publicaciones, sube archivos reales (APK, ZIP, PDF,
   RBXM... hasta MAX_FILE_MB=200MB por defecto) e imágenes de portada.
   Los visitantes descargan sin registro; cada descarga suma al contador.

LIMITACIONES EN PLAN GRATIS:
- La base SQLite y los archivos subidos viven en el filesystem efímero de
  Render: se pierden en cada redeploy/reinicio/spin-down.
- Para producción real: usa almacenamiento externo (S3 / Cloudflare R2 /
  Supabase Storage) para archivos + Postgres para la base, revisa
  seguridad (HTTPS, sesiones, límites), y publica solo contenido propio
  o autorizado. Los archivos EXE/APK deben revisarse antes de publicarlos.
