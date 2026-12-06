# Карты предписаний ISOXML

**ISOXML** (ISO 11783) — стандарт обмена данными между сельскохозяйственной техникой и системами управления фермой. Field Mapper currently offers two different exports: a TaskData ZIP and a legacy XML export. The legacy `export_isoxml` endpoint emits the library's custom `<TASKFILE>` schema; it is not standard ISO 11783 TaskData and must not be treated as terminal-ready ISOXML.

The TaskData ZIP contains `TASKDATA/TASKDATA.xml` and a GRD binary grid. Its grid origin, ascending row order and DDI 0006 mass-rate encoding follow the ISO 11783-10/11 field definitions. The generated package is parsed for XML well-formedness, but is not validated against the official XSD or tested on a tractor terminal. Terminal compatibility remains unverified.

## 🎯 Назначение

Стандартные TaskData файлы используются для:
- **Карт предписаний (Task File)** для дифференцированного внесения удобрений
- Совместимости с техникой **John Deere, Claas, Case IH, New Holland**
- Загрузки в терминалы бортовых компьютеров

---

## 📤 Экспорт из Field Mapper

### Через веб-интерфейс

1. Откройте **страницу поля** (через список полей → клик на поле)
2. Убедитесь что есть **зоны** (после загрузки TIFF файла)
3. Нажмите кнопку **"Экспорт ISOXML"** 🚜

![ISOXML Export Button](../assets/isoxml-export-btn.png)

### Через API

```bash
curl -O http://localhost/api/field/export/isoxml/1
```

Где `1` — ID поля.

---

## 📊 Как рассчитываются нормы внесения

Field Mapper автоматически рассчитывает нормы внесения на основе **NDVI зон**:

| Зона | NDVI диапазон | Норма внесения | Цвет |
|------|---------------|----------------|------|
| **Низкая** | < 0.4 | 150 кг/га | 🔴 Красный |
| **Средняя** | 0.4 – 0.6 | 250 кг/га | 🟡 Жёлтый |
| **Высокая** | > 0.6 | 350 кг/га | 🟢 Зелёный |

### Пример расчёта

Для поля 50 га с тремя зонами:

| Зона | Площадь | NDVI | Норма | Всего удобрений |
|------|---------|------|-------|-----------------|
| Низкая | 15 га | 0.25 | 150 кг/га | 2 250 кг |
| Средняя | 25 га | 0.55 | 250 кг/га | 6 250 кг |
| Высокая | 10 га | 0.78 | 350 кг/га | 3 500 кг |
| **Итого** | **50 га** | — | — | **12 000 кг** |

Rates are expressed as kilograms of product per hectare. They are not nutrient kg/ha unless the product composition is known and the conversion is explicitly made. Product composition and agronomic suitability are not validated by these example defaults.

---

## 📁 Legacy XML export format

The **Export ISOXML** endpoint currently returns the custom `<TASKFILE>` XML below. This is an application-specific format, not ISO 11783 TaskData. The diagram describes its structure only; it is not suitable for direct import into tractor terminals.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<TASKFILE Version="4.0" xmlns="http://www.isobus.net/isobus/TaskFile">
  <TASK TaskId="T1" TaskDesignator="Field_Поле №1" TaskType="1">
    <FIELD FieldId="F1" FieldDesignator="Поле №1">
      <ZONE ZoneId="Z1_1" ZoneDesignator="Низкая" ZoneColor="ff4d4d">
        <PRESCRIPTION ProductType="1" Rate="150" RateUnit="3"/>
        <POLYGON PolygonType="1">
          <POINT A="18.72" B="48.12"/>
          <POINT A="18.78" B="48.12"/>
          ...
        </POLYGON>
      </ZONE>
      <!-- Другие зоны -->
    </FIELD>
  </TASK>
</TASKFILE>
```

### Расшифровка элементов

| Элемент | Описание |
|---------|----------|
| `TASKFILE` | Корневой элемент, версия формата |
| `TASK` | Задача на внесение (Type 1 = Application) |
| `FIELD` | Поле с границами |
| `ZONE` | Зона внесения с цветом и нормой |
| `PRESCRIPTION` | Рекомендация по внесению |
| `Rate` | Норма внесения (кг/га) |
| `RateUnit="3"` | Единица измерения: kg/ha |
| `POLYGON` | Геометрия зоны (координаты WGS84) |

---

## 🚜 TaskData ZIP and terminal validation

Use the separate TaskData ZIP export for ISO 11783-style transfer. It contains `TASKDATA/TASKDATA.xml` and its referenced `GRD00000.bin`. The package has not been validated against the official XSD or tested on John Deere, Claas, Case IH, or another real terminal. Verify it with the target terminal vendor before field use.

The configured fallback rates are software defaults, not agronomic recommendations. Rates mean kilograms of product per hectare; no nutrient concentration conversion is performed. Product identity, nutrient analysis, and crop-specific suitability must be checked independently.

1. Extract the TaskData ZIP without renaming or omitting its files.
2. Validate it with the intended terminal or its vendor's import tool before use.
3. Confirm field boundary, grid orientation, product, displayed rate, and units on that terminal.

---

## 🔧 Настройка норм внесения

Current fallback values in code are:
- Низкая зона: 150 кг/га
- Средняя зона: 250 кг/га
- Высокая зона: 350 кг/га

These are not validated agronomic recommendations. Crop profiles and fallback values live in `src/services/crop_classifier.py` and `src/services/rate_resolver.py`; the legacy exporter does not implement the NDVI thresholds shown in older examples.

---

## ⚠️ Ограничения

- **Минимальный размер зоны:** 0.5 га (мелкие зоны игнорируются)
- **Формат координат:** WGS84 (EPSG:4326)
- **Максимум зон:** 5 на поле (для упрощения работы техники)

---

## 📚 Дополнительные ресурсы

- [ISO 11783 стандарт](https://www.iso.org/standard/72947.html)
- [ISOXML TaskFile спецификация](https://www.isobus.net/)

---

## ❓ FAQ

### Q: Можно ли экспортировать все поля сразу?

A: Да, используйте массовый экспорт через API:

```bash
curl -X POST http://localhost/api/field/export/isoxml/all
```

### Q: Поддерживается ли переменное внесение (VRA)?

A: Да, ISOXML TaskFile содержит зоны с разными нормами — это и есть VRA (Variable Rate Application).

### Q: Как проверить файл перед загрузкой в технику?

A: Откройте `TASKDATA.XML` в любом XML-редакторе и проверьте структуру. Также можно использовать [ISOXML Viewer](https://github.com/ISOBLUE/isoxml).

---

*Последнее обновление: 24 марта 2026 г.*
