# PDF Duplex Print (`pdfduplexprint`)

Visor de documentos PDF para Linux (PyQt5 + CUPS + Poppler `pdftoppm`) diseñado para **impresión manual a doble cara guiada** en impresoras sin dúplex automático (como Epson L3250, L3250 series, etc.).

---

## Funcionalidades principales

### 1. Visor PDF y Miniaturas
- **Visor de miniaturas a la izquierda (2 páginas por fila):** carga asíncrona en segundo plano, resaltado de página activa y salto directo con clic.
- **Carga y recarga rápida:**
  - Botón **Abrir PDF** o **arrastrar y soltar (Drag & Drop)** directamente sobre la ventana.
  - Botón **Recargar** para volver a leer el archivo desde disco manteniendo la página actual.
  - Botón **Cerrar PDF** para limpiar la vista previa y restablecer la sesión.
  - Apertura directa desde terminal o gestor de archivos (`pdf-duplex-printer archivo.pdf`).
- **Ajuste automático de zoom:** al abrir un documento calcula automáticamente el zoom para ajustar la página a la altura de la ventana.
- **Rango de zoom amplio:** de **10% a 300%**.
- **Barra de herramientas ocultable:** se puede mostrar u ocultar con `Ctrl + T` o clic derecho sobre la ventana.
- **Ventana optimizada:** abre ocupando todo el alto disponible de la pantalla y hasta `1450 px` de ancho.

### 2. Impresión Doble Cara Guiada (Pestaña *Imprimir*)
- **Flujo en 2 pasos:**
  1. **1. Imprimir Páginas Impares:** genera y envía a la impresora solo las páginas en posición impar del rango seleccionado.
  2. **2. Ya terminó — Imprimir Páginas Pares:** tras dar la vuelta al bloque de hojas y confirmar, envía las páginas pares en el orden correspondiente.
- **Rango personalizado y copias:** permite imprimir todas las páginas o un rango específico (ej. `1-8, 10`) y definir cantidad de copias.
- **Imprimir solo 2ª pasada (Pares) directo:** envía únicamente las páginas pares sin necesidad de ejecutar la 1ª pasada (de menor a mayor por defecto, o invertido si está marcado en *Impresora y Orden*).
- **Imprimir página actual:** envía directamente la página que se está visualizando.
- **Página en blanco automática:** si el total de páginas seleccionadas es impar, agrega automáticamente una hoja en blanco al final de las pares (al final en orden normal, o al inicio cuando se imprime invertido de mayor a menor).

### 3. Configuración de Impresora y Orden (Pestaña *Impresora y Orden*)
- **Detección automática de impresoras CUPS** (`lpstat`) con botón de actualización y selección predeterminada.
- **Ajustar al área de impresión (`fit-to-page`):** escala automáticamente páginas más pequeñas o más grandes al tamaño de papel configurado en la impresora.
- **Modos de apilado:**
  - **Boca arriba — Orden normal (Epson L3250):** envía las pares de menor a mayor (`2, 4, 6...`) y agrega la hoja en blanco al final si el total es impar.
  - **Boca abajo — Invertir 2ª pasada:** envía las pares de mayor a menor (`...6, 4, 2`) y agrega la hoja en blanco al inicio si el total es impar.
  - **Una sola cara (impresión normal):** imprime todas las páginas seleccionadas de corrido.
- **Invertir 2ª pasada directa (de mayor a menor):** casilla independiente para invertir el orden cuando se usa *Imprimir solo 2ª pasada (Pares) directo*.

### 4. Mantenimiento y Cola de Impresión (Pestaña *Opciones*)
- **Comprobar cabezales (Test de inyectores):** ejecuta `escputil -n -q -P <impresora>`.
- **Limpieza de cabezal:** solicita confirmación previa y ejecuta `escputil -c -q -P <impresora>`.
- **Abrir Epson Printer Utility:** acceso directo a la utilidad oficial de Epson.
- **Cancelar todas las tareas de impresión:** envía la orden de eliminación de trabajos pendientes a la impresora seleccionada y al sistema (`lprm -P <impresora> -`, `cancel -a <impresora>` y `cancel -a`).

---

## Atajos de teclado y mouse

| Atajo | Acción |
| :--- | :--- |
| `Ctrl + 1` | 1. Imprimir Páginas Impares |
| `Ctrl + 2` | 2. Ya terminó — Imprimir Páginas Pares |
| `Ctrl + 3` | Imprimir solo 2ª pasada (Pares) directo |
| `Ctrl + P` | Imprimir página actual |
| `Ctrl + Scroll` | Aumentar o reducir zoom (`±10%`) |
| `F` | Ajustar zoom a la altura de la página |
| `W` | Ajustar zoom al ancho de la página |
| `Shift + Scroll` | Avanzar o retroceder de página |
| `PgDown` / `PgUp` | Página siguiente / anterior |
| `Ctrl + PgDown` / `Ctrl + PgUp` | Saltar 2 páginas adelante / atrás |
| `←` / `→` | Página anterior / siguiente |
| `↑` / `↓` | Subir / bajar fila en miniaturas (`±2` páginas) |
| `Home` / `End` | Ir a la primera / última página |
| `Ctrl + T` | Mostrar / ocultar barra de herramientas |

---

## Requisitos del sistema (Linux)
- Python 3
- `PyQt5` y `pypdf`
- Utilidades del sistema: `cups` (`lp`, `lpstat`, `lprm`, `cancel`), `poppler-utils` (`pdftoppm`) y `escputil` (para mantenimiento de cabezales Epson).

## Ejecución
```bash
python3 pdf_duplex_printer.py [ruta_al_archivo.pdf]
```
