-- Un correo puede ver varios nadadores. No borra cuentas ni fichas.
-- La ficha que ya estaba en usuarios.id_nadador se copia aquí.
CREATE TABLE IF NOT EXISTS cuentas_fichas (
    id_usuario INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    id_nadador INTEGER NOT NULL REFERENCES nadadores(id) ON DELETE CASCADE,
    PRIMARY KEY (id_usuario, id_nadador)
);

INSERT INTO cuentas_fichas (id_usuario, id_nadador)
SELECT id, id_nadador
FROM usuarios
WHERE id_nadador IS NOT NULL
ON CONFLICT DO NOTHING;
