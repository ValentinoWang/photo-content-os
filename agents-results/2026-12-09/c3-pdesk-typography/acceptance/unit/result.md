# Machine evidence

- Run ID: typography
- Status: PASS
- Source identity: faa7888482d1a56131d27f41403ceb7b01d61a6a
- Layer: machine/unit

## Execution

Recorded at: 2026-12-09T19:37:41.151255+00:00

## Command 1

```
python3 -m json.tool design/typography-contract.json
```

Exit code: 0

```
        "headingRatio": 1.15
    },
    "hierarchy": [
        [
            "pageTitle",
            ">=",
            "secondaryPageTitle"
        ],
        [
            "secondaryPageTitle",
            ">",
            "cardTitle"
        ],
        [
            "cardTitle",
            ">=",
            "sectionTitle"
        ],
        [
            "sectionTitle",
            ">=",
            "fieldLabel"
        ],
        [
            "fieldLabel",
            ">",
            "body"
        ],
        [
            "rowTitle",
            ">",
            "body"
        ],
        [
            "body",
            ">=",
            "note"
        ],
        [
            "note",
            ">=",
            "label"
        ]
    ],
    "primitives": {
        "sectionHeader": {
            "web": [
                "h2.sec-title",
                "[data-typo-role=heading]"
            ],
            "flutter": [
                "AppSectionTitle"
            ],
            "uniapp": [
                ".section-title"
            ]
        },
        "fieldHeader": {
            "web": [
                ".field-label",
                "label[data-field]"
            ],
            "flutter": [
                "AppFieldGroup"
            ],
            "uniapp": [
                ".field-label"
            ]
        }
    },
    "isolated": {
        "display": [],
        "micro": [],
        "frozen": []
    },
    "forbidTokenNamePatterns": [
        "^--[a-z0-9-]*font-\\d+(?:-\\d+)?$",
        "^--[a-z0-9-]*fs-\\d+(?:-\\d+)?$"
    ]
}
```

## Command 2

```
python3 -m json.tool design/typography-debt-baseline.json
```

Exit code: 0

```
{
    "schema": "typography-debt-baseline/v1",
    "project": "photo-content-os",
    "debtCounts": {
        "pixelWashedTokens": 0,
        "rawFontSizes": 352,
        "tailwindArbitraryFontSizes": 0,
        "webMixedUnitFiles": 0,
        "miniUniappMixedUnitFiles": 0,
        "fontSizeImportant": 0,
        "flutterTextThemeInversions": 0
    },
    "totalDebt": 352,
    "sha256": "b2b13040a9b9870d28d5fe9ba1c84caee71a70331bfd50a93946acaf0f98add8"
}
```
