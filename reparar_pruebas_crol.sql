-- Une alias "Crol" / textos largos al catálogo 50 Libre sin borrar filas.
-- El detalle largo se conserva en observaciones.

UPDATE tiempos_entrenamiento
SET
  observaciones = CASE
    WHEN length(trim(prueba)) > 12
      OR position(' - ' in prueba) > 0
      OR position('(' in prueba) > 0
    THEN
      CASE
        WHEN coalesce(trim(observaciones), '') = '' THEN prueba
        WHEN position(prueba in coalesce(observaciones, '')) > 0 THEN observaciones
        ELSE prueba || E'\n' || observaciones
      END
    ELSE observaciones
  END,
  prueba = '50 Libre'
WHERE lower(prueba) LIKE '%crol%'
   OR lower(prueba) LIKE '%crawl%';

-- Verificación
SELECT id, prueba, left(coalesce(observaciones, ''), 100) AS obs
FROM tiempos_entrenamiento
WHERE lower(coalesce(prueba, '')) LIKE '%crol%'
   OR lower(coalesce(prueba, '')) LIKE '%crawl%'
   OR (prueba = '50 Libre' AND coalesce(observaciones, '') ILIKE '%crol%')
ORDER BY id;
