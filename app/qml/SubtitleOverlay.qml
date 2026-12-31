import QtQuick
import QtQuick.Window
import QtQuick.Controls.Basic
import QtQuick.Layouts

Window {
    id: rootWin
    visible: true
    flags: Qt.FramelessWindowHint | Qt.Window
    color: "transparent"
    title: "譯活 EvoInterpreter"  // 刻意不翻譯：uia_speakers 以此標題排除自身視窗

    // --- Stitch 設計系統動態調色盤（由 bridge.skinPalette 提供即時切換） ---
    readonly property var pal: bridge.skinPalette
    readonly property color cBgBase: pal.bg_base || "#0A0E17"
    readonly property color cBgHeader: pal.bg_header || "#181B25"
    readonly property color cBgCard: pal.bg_card || "#1C1F29"
    readonly property color cBgCardLive: pal.bg_card_live || "#262A34"
    readonly property color cBgPill: pal.bg_pill || "#1C1F29"
    readonly property color cBgPillHover: pal.bg_pill_hover || "#262A34"
    readonly property color cBorder: pal.border || "#31353F"
    readonly property color cBorderSubtle: pal.border_subtle || "#3C4A42"
    readonly property color cTextPrimary: pal.text_primary || "#DFE2EF"
    readonly property color cTextSecondary: pal.text_secondary || "#BBCABF"
    readonly property color cAccent: pal.accent || "#4EDEA3"
    readonly property color cAccentDeep: pal.accent_deep || "#10B981"
    readonly property color cAccentText: pal.accent_text || "#052216"
    readonly property color cSecondary: pal.secondary || "#7BD0FF"
    readonly property color cDanger: pal.danger || "#FF7979"
    readonly property color cDangerBg: pal.danger_bg || "#93000A"
    readonly property color cDangerText: pal.danger_text || "#FFDAD6"
    // v3.44 會議小幫手：叫到你／問你的那張卡（琥珀色邊框＋標籤；標籤字用深色，任何配色上對比都夠）
    readonly property color cAlert: pal.alert || "#F5B83D"
    readonly property color cAlertText: pal.alert_text || "#231600"
    readonly property bool isLightSkin: !!pal.is_light
    readonly property bool isCinema: bridge.subtitleMode
    // v3.24 鐵則 U26：畫面上看得到的字幕卡（自動消失藏起來的不算）
    readonly property bool noCards: bridge.visibleCardCount === 0
    // 一般模式：這次開始後出現過字幕，畫面空了就保持空白，不再顯示開始前的提示；停止／重新開始才重來
    property bool runHadSubtitles: false
    readonly property bool runningNow: bridge.isRunning
    onRunningNowChanged: runHadSubtitles = false
    onNoCardsChanged: if (!noCards && runningNow) runHadSubtitles = true
    readonly property bool showEmptyHint: noCards && !(runningNow && runHadSubtitles)
    // 電影模式：中間的提示跟工具列一起——滑鼠離開視窗就隱藏，滑鼠移回來才顯示（擺視窗的參考點）
    readonly property bool showCinemaHint: noCards && cinFade > 0.01
    readonly property var ctb: bridge.cinemaToolbarPrefs
    readonly property var ntb: bridge.normalToolbarPrefs  // v3.26：一般模式工具列的字幕顯示快速調整
    // v3.37：字幕裡最後一次用滑鼠反白的字或片語（工具列「📚 查字典」查這個）
    property string lookupText: ""
    // v3.39：工具列 🔒 排列鎖（兩種模式共用；每次開 App 都是鎖著；切模式也重新鎖上）
    property bool toolbarUnlocked: false
    function dictTip() {
        return rootWin.tx("線上查字典：先在字幕裡用滑鼠反白要查的字或片語（在字上按住拖曳，或雙擊一個詞），再按這裡")
               + (rootWin.lookupText.length > 0 ? "\n" + rootWin.tx("要查的：") + rootWin.lookupText : "")
    }
    // v3.37：這一點是不是正好在某張字幕卡的「字」上（電影模式拖曳視窗的感應層用：字上讓給反白，其他地方照樣拖曳）
    function glyphUnder(item, x, y) {
        if (!subtitleList.visible)
            return false
        var q = subtitleList.mapFromItem(item, x, y)
        var d = subtitleList.itemAt(q.x + subtitleList.contentX, q.y + subtitleList.contentY)
        if (!d || !d.visible || d.overGlyph === undefined)
            return false
        var r = d.mapFromItem(subtitleList, q.x, q.y)
        return d.overGlyph(r.x, r.y)
    }
    readonly property bool isCjkTarget: /^(zh|ja|yue)/i.test(bridge.targetLanguage || "")  // v3.14：中日文譯文段落之間不加空白
    readonly property int cinH: 25
    readonly property int cinFontPx: Math.max(10, bridge.effFontToolbar - 1)
    // 介面語言：讀 bridge.uiLang 讓所有綁定在切換語言時自動重算；英文由 Python i18n 查表（含動態樣板）
    function tx(s) { return bridge.uiLang === "zh" ? s : bridge.trText(s) }
    // v3.40：開／關兩種字的按鈕寬度量「比較寬的那個」（中文「置頂中」比「置頂」長，西文「Encima」比「Fijado」長）
    FontMetrics { id: fmWider; font.family: "Microsoft JhengHei UI"; font.pixelSize: 14; font.bold: true }
    function wider(a, b) { return fmWider.advanceWidth(a) >= fmWider.advanceWidth(b) ? a : b }
    // 全域快捷鍵（v3.8.0 可自訂）：在說明文字後附上目前的組合鍵；未指定時只顯示說明
    function hkKey(action) { return bridge.hotkeyLabels[action] || "" }
    function withKey(s, action) { var k = rootWin.hkKey(action); return k.length > 0 ? rootWin.tx(s) + " (" + k + ")" : rootWin.tx(s) }
    function hkHint() {
        // 穿透鍵另有獨立徽章，這裡不重複
        var pairs = [["abort", "強制中斷"], ["toggle_visible", "隱藏"], ["toggle_running", "開始／暫停"]]
        var parts = []
        for (var i = 0; i < pairs.length; i++) {
            var k = rootWin.hkKey(pairs[i][0])
            if (k.length > 0) parts.push(k + " " + rootWin.tx(pairs[i][1]))
        }
        return parts.slice(0, 2).join("　")
    }
    // 電影模式滑鼠離開字幕框：外框、工具列與底透（由目前 % 漸變至 0%）一起淡出；滑鼠回來時同步恢復。
    // 只對數值做動畫（不對顏色做 ColorAnimation），不影響皮膚切換無閃爍原則。
    property real cinFade: (!isCinema || rootWin.toolbarUnlocked || bridge.pointerInside || cinemaHover.hovered || bridge.isPickingWindow) ? 1.0 : 0.0
    Behavior on cinFade { NumberAnimation { duration: rootWin.cinFade < 0.5 ? 220 : 650; easing.type: Easing.InOutQuad } }
    // 下限 0.012：Windows 對 alpha 完全為 0 的像素不送滑鼠事件，完全透明後滑鼠回來會偵測不到而無法恢復
    readonly property real effOpacity: isCinema ? Math.max(0.012, bridge.overlayOpacity * cinFade) : bridge.overlayOpacity

    // v3.18：Windows 內建圖示字型（Win11 Segoe Fluent Icons，Win10 Segoe MDL2 Assets；同一組字碼）
    readonly property string iconFont: Qt.fontFamilies().indexOf("Segoe Fluent Icons") >= 0 ? "Segoe Fluent Icons" : "Segoe MDL2 Assets"
    // 系統音訊＝工作列右下角的喇叭（Volume3 E995）、麥克風（E720）、Teams 專屬＝會議成員（People E716，Teams 紫；
    // 不放 Microsoft Teams 官方 logo：商標不能隨便內嵌在第三方程式裡）
    readonly property var mSources: [
        { text: rootWin.tx("系統音訊"), value: "system_loopback", icon: "\ue995" },
        { text: rootWin.tx("Teams專屬"), value: "teams_process", icon: "\ue716", iconColor: "#7B83EB" },
        { text: rootWin.tx("🎯 鎖定視窗"), value: "locked_window" },
        { text: rootWin.tx("麥克風"), value: "microphone", icon: "\ue720" },
        { text: rootWin.tx("🔁 雙向對話"), value: "two_way" }
    ]
    readonly property var mSrcLangs: [
        { text: rootWin.tx("自動偵測"), value: "auto" },
        { text: rootWin.tx("英文 EN"), value: "en" },
        { text: rootWin.tx("日文 JA"), value: "ja" },
        { text: rootWin.tx("韓文 KO"), value: "ko" },
        { text: rootWin.tx("中文 ZH"), value: "zh" },
        { text: rootWin.tx("德文 DE"), value: "de" },
        { text: rootWin.tx("法文 FR"), value: "fr" },
        { text: rootWin.tx("西文 ES"), value: "es" },
        { text: rootWin.tx("越文 VI"), value: "vi" },
        { text: rootWin.tx("泰文 TH"), value: "th" },
        { text: rootWin.tx("印尼 ID"), value: "id" },
        { text: rootWin.tx("葡文 PT"), value: "pt" },
        { text: rootWin.tx("義文 IT"), value: "it" },
        { text: rootWin.tx("俄文 RU"), value: "ru" },
        { text: rootWin.tx("阿文 AR"), value: "ar" }
    ]
    readonly property var mDstLangs: [
        { text: rootWin.tx("繁體中文"), value: "zh-TW" },
        { text: rootWin.tx("簡體中文"), value: "zh-CN" },
        { text: "English", value: "en" },
        { text: rootWin.tx("日本語"), value: "ja" },
        { text: "한국어", value: "ko" },
        { text: "Deutsch", value: "de" },
        { text: "Français", value: "fr" },
        { text: "Español", value: "es" },
        { text: "Tiếng Việt", value: "vi" },
        { text: "ไทย", value: "th" },
        { text: "Indonesia", value: "id" },
        { text: "Português", value: "pt" },
        { text: "Italiano", value: "it" },
        { text: "Русский", value: "ru" },
        { text: "العربية", value: "ar" }
    ]
    readonly property var mEngines: [
        { text: rootWin.tx("智慧自動"), value: "auto_best" },
        { text: rootWin.tx("離線翻譯"), value: "offline_nmt" },
        { text: rootWin.tx("免費線上"), value: "free_builtin" },
        { text: "LM Studio", value: "lm_studio" },
        { text: "Ollama", value: "ollama" }
    ]
    readonly property var mOnline: [
        { text: rootWin.tx("線上自動"), value: "auto_online" },
        { text: "Google GTX", value: "google_gtx" },
        { text: "Google Web", value: "google_clients5" },
        { text: "MyMemory", value: "mymemory" }
    ]
    readonly property var mSkins: [
        { text: rootWin.tx("🎨 曜石演播"), value: "obsidian_studio", swatch: "#4EDEA3" },
        { text: rootWin.tx("🎨 北歐霜白"), value: "nordic_frost", swatch: "#4F46E5" },
        { text: rootWin.tx("🎨 極簡影院"), value: "cinema_noir", swatch: "#E4E4E7" },
        { text: rootWin.tx("🎨 琥珀錄音"), value: "amber_master", swatch: "#F59E0B" },
        { text: rootWin.tx("🎨 靜謐松青"), value: "botanical_sage", swatch: "#34D399" },
        { text: rootWin.tx("🎨 高對比黑"), value: "high_contrast_dark", swatch: "#FFE600" },
        { text: rootWin.tx("🎨 高對比白"), value: "high_contrast_light", swatch: "#943500" }
    ]

    function withAlpha(col, a) {
        return Qt.rgba(col.r, col.g, col.b, Math.max(0.0, Math.min(1.0, a)))
    }

    // v3.14 原文顏色導讀用色（StyledText 需要 #AARRGGBB 字串）
    function argbHex(col, a) {
        function h(v) { var s = Math.round(Math.max(0, Math.min(1, v)) * 255).toString(16); return s.length < 2 ? "0" + s : s }
        return "#" + h(a) + h(col.r) + h(col.g) + h(col.b)
    }
    readonly property string guideFreshColor: argbHex(cTextPrimary, 1.0)
    readonly property string guideDimColor: argbHex(cSecondary, isLightSkin ? 0.55 : 0.45)
    // v3.22.1：分界那一個字依小數位置在全亮與半透明之間漸變，每一幀都在動（≥30fps），不是一個字一個字跳
    function guideMix(w) {
        var f = cTextPrimary, d = cSecondary, da = isLightSkin ? 0.55 : 0.45
        w = Math.max(0, Math.min(1, w))
        return argbHex(Qt.rgba(f.r + (d.r - f.r) * w, f.g + (d.g - f.g) * w, f.b + (d.b - f.b) * w, 1), 1.0 + (da - 1.0) * w)
    }

    // v4.0.11 阿拉伯文（由右到左）：規則跟 app/bidi.py 的 is_rtl 相同（tests/test_arabic.py 拿同一批例子對照）。
    // 一行的方向看第一個有方向的字：前面加了 [講者]、或句子用英文品牌名開頭，句點和「⋯」就跑到錯的那一邊，
    // 所以由右到左的行最前面加一個看不見的 RLM（U+200F）。
    function isRtl(s) {
        if (!s) return false
        var r = String(s).match(/[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFC]/g)
        if (!r) return false
        var rtl = 0, other = 0
        for (var ch of String(s)) {
            if (/[\u05D0-\u05EA\u05EF-\u05F2\u0620-\u064A\u066E\u066F\u0671-\u06D3\u06D5\u06E5\u06E6\u06EE\u06EF\u06FA-\u06FC\u06FF\u0750-\u077F\u0870-\u0887\u08A0-\u08C9\uFB1D-\uFDFB\uFE70-\uFEFC]/.test(ch)) rtl++
            else if (ch.toLowerCase() !== ch.toUpperCase() || /[\u0E00-\u0E3A\u0E40-\u0E46\u3041-\u30FF\u3400-\u9FFF\uAC00-\uD7AF]/.test(ch)) other++
        }
        return rtl > 0 && rtl >= other
    }

    function escapeStyled(s) {
        if (!s) return ""
        return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    }

    // --- 可重複使用的 Stitch 下拉選單元件（消除重複樣式程式碼） ---
    component StitchCombo: ComboBox {
        id: scBox
        property var itemsModel: []
        property string currentVal: ""
        property string tipText: ""
        property bool accentBorder: false
        property bool showColorDot: false
        property int fontPx: bridge.effFontToolbar
        property int popupMinWidth: 148
        property bool previewFont: false  // 字型選單：每個項目以該字型本身顯示
        readonly property int rowH: Math.max(28, fontPx + 14)  // 下拉清單每一項的高度
        signal valueChosen(string val)

        model: itemsModel
        textRole: "text"
        enabled: !bridge.isClickThrough
        implicitHeight: rootWin.ctrlH
        ToolTip.visible: hovered && tipText.length > 0
        ToolTip.delay: 420
        ToolTip.text: tipText

        function syncIndex() {
            if (!itemsModel) return
            for (var i = 0; i < itemsModel.length; i++) {
                if (itemsModel[i].value === currentVal) {
                    currentIndex = i
                    return
                }
            }
        }

        Component.onCompleted: syncIndex()
        onCurrentValChanged: syncIndex()
        onItemsModelChanged: syncIndex()
        Connections {
        target: bridge
        function onPrefsChanged() {
            rootWin.applyTbOrder(controlDeck, null, bridge.normalToolbarOrder)
            rootWin.applyTbOrder(cinemaFlow, cinemaGrip, bridge.cinemaToolbarOrder)
        }
    }
    Connections {
            target: bridge
            function onPrefsChanged() { scBox.syncIndex() }
        }
        onActivated: function(idx) {
            if (itemsModel && idx >= 0 && idx < itemsModel.length) {
                var val = itemsModel[idx].value
                Qt.callLater(function() { scBox.valueChosen(val) })
            }
        }

        background: Rectangle {
            radius: 7
            color: scBox.hovered ? rootWin.cBgPillHover : rootWin.cBgPill
            border.color: scBox.accentBorder ? rootWin.cAccent : (scBox.hovered ? rootWin.cAccent : rootWin.cBorder)
            border.width: scBox.accentBorder ? 1.4 : 1
        }

        indicator: Text {
            x: scBox.width - width - 8
            y: scBox.topPadding + (scBox.availableHeight - height) / 2
            text: "▾"
            color: rootWin.cTextSecondary
            font.family: "Microsoft JhengHei UI"
            font.pixelSize: Math.max(10, scBox.fontPx - 1)
        }

        readonly property var curItem: (itemsModel && currentIndex >= 0 && currentIndex < itemsModel.length) ? itemsModel[currentIndex] : null

        contentItem: Item {
            implicitWidth: scLabel.implicitWidth + 31 + (scIcon.visible ? scIcon.implicitWidth + 6 : 0)
            implicitHeight: scLabel.implicitHeight
            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 9
                anchors.rightMargin: 22
                spacing: 6
                Text {
                    id: scIcon
                    // v3.18：項目有 icon（系統圖示字型的字碼）時顯示在文字前面
                    visible: !!(scBox.curItem && scBox.curItem.icon)
                    text: visible ? scBox.curItem.icon : ""
                    color: (scBox.curItem && scBox.curItem.iconColor) ? scBox.curItem.iconColor : rootWin.cTextPrimary
                    font.family: rootWin.iconFont
                    font.pixelSize: scBox.fontPx
                    verticalAlignment: Text.AlignVCenter
                    Layout.alignment: Qt.AlignVCenter
                }
                Text {
                    id: scLabel
                    Layout.fillWidth: true
                    text: scBox.displayText
                    color: rootWin.cTextPrimary
                    font.family: "Microsoft JhengHei UI"
                    font.pixelSize: scBox.fontPx
                    elide: Text.ElideRight
                    verticalAlignment: Text.AlignVCenter
                }
            }
        }

        delegate: ItemDelegate {
            width: Math.max(scBox.width, scBox.popupMinWidth - 12)
            implicitHeight: scBox.rowH
            // v3.24：上下留白一樣（最後一項離底部框線太窄）。樣式預設的上下內距不對稱，
            // 文字被往下推；改成上下 0、整列高度置中。
            topPadding: 0
            bottomPadding: 0
            leftPadding: 10
            rightPadding: 10
            contentItem: RowLayout {
                spacing: 7
                Rectangle {
                    visible: scBox.showColorDot
                    width: 9
                    height: 9
                    radius: 5
                    color: (modelData && modelData.swatch) ? modelData.swatch : rootWin.cAccent
                    border.color: rootWin.cBorder
                    border.width: 1
                }
                Text {
                    visible: !!modelData.icon
                    text: modelData.icon ? modelData.icon : ""
                    color: modelData.iconColor ? modelData.iconColor : (highlighted ? rootWin.cAccentText : rootWin.cTextPrimary)
                    font.family: rootWin.iconFont
                    font.pixelSize: scBox.fontPx
                    verticalAlignment: Text.AlignVCenter
                    Layout.alignment: Qt.AlignVCenter
                }
                Text {
                    Layout.fillWidth: true
                    text: modelData.text
                    color: highlighted ? rootWin.cAccentText : rootWin.cTextPrimary
                    font.family: scBox.previewFont ? modelData.value : "Microsoft JhengHei UI"
                    font.pixelSize: scBox.previewFont ? scBox.fontPx + 2 : scBox.fontPx
                    font.bold: scBox.currentVal === modelData.value
                    verticalAlignment: Text.AlignVCenter
                    elide: Text.ElideRight
                }
            }
            background: Rectangle {
                color: highlighted ? rootWin.cAccentDeep : rootWin.cBgHeader
            }
        }

        popup: Popup {
            objectName: "scPopup"
            // 獨立彈出視窗：電影字幕條很矮時，下拉清單仍可完整顯示在字幕條外（Qt 6.8+）
            popupType: Popup.Window
            // v3.11：清單視窗沒有 owner，主視窗重設「鎖定最上層」（HWND_TOPMOST）後會蓋在清單上面 → 每次打開都把清單視窗提到最上
            onOpened: { var w = contentItem.Window.window; if (w && w !== rootWin) w.raise() }
            y: scBox.height + 3
            width: Math.max(scBox.width, scBox.popupMinWidth)
            // v3.24：清單太長要捲動時，高度剛好放整數個項目（最後一項不會被切一半、上下留白一樣）
            implicitHeight: Math.min(contentItem.implicitHeight, Math.floor(294 / scBox.rowH) * scBox.rowH) + 6
            padding: 3
            contentItem: ListView {
                objectName: "scList"
                clip: true
                implicitHeight: contentHeight
                model: scBox.popup.visible ? scBox.delegateModel : null
                currentIndex: scBox.highlightedIndex
                ScrollIndicator.vertical: ScrollIndicator { }
            }
            background: Rectangle {
                color: rootWin.cBgHeader
                border.color: rootWin.cAccent
                border.width: 1
                radius: 8
            }
        }
    }

    // --- 可重複使用的 Stitch 膠囊按鈕 ---
    // v3.39 工具列排列。
    // 疊在工具列 Flow 上面，只有 🔓 解鎖時才出現（鎖著時完全不擋滑鼠，工具列照常使用）：
    // 按住框框拖曳 → 放開的位置插進去（藍色直線標出會放在哪）；滑到框框上 → 右上角出現 ×，按了拿掉這個框框
    // （＝取消設定裡的勾選）；沒有勾選的框框（🔒、開始、⚙…）不出現 ×。按 🔒 不拖曳＝鎖定。電影模式按空白處照樣移動視窗。
    component TbArranger: Item {
        id: arr
        property Item flow: null
        property Item fixedFirst: null
        property bool cinema: false
        property Item hoverBox: null
        property Item dragBox: null
        property Item dropBox: null
        property bool dropAfter: false
        property bool dragging: false
        property bool closeHot: false
        property bool closeArmed: false
        property real pressX: 0
        property real pressY: 0
        property real curX: 0
        property real curY: 0
        readonly property int closeSize: Math.max(14, Math.round(rootWin.ctrlH * 0.5))
        visible: rootWin.toolbarUnlocked && flow !== null
        z: 50

        function isBox(c) { return c !== null && c !== undefined && c.tbKey !== undefined && c.tbKey !== "" && c.visible && c.width > 0 }
        function boxAt(x, y) {
            var c = flow ? flow.childAt(x, y) : null
            return isBox(c) ? c : null
        }
        function nearestBox(x, y) {
            var best = null, bd = 1e12
            for (var i = 0; i < flow.children.length; ++i) {
                var c = flow.children[i]
                if (!isBox(c)) continue
                var dx = x < c.x ? c.x - x : (x > c.x + c.width ? x - c.x - c.width : 0)
                var dy = y < c.y ? c.y - y : (y > c.y + c.height ? y - c.y - c.height : 0)
                var d = dx * dx + dy * dy * 9
                if (d < bd) { bd = d; best = c }
            }
            return best
        }
        function removable(b) { return b !== null && b !== undefined && rootWin.tbRemovable(arr.cinema, b.tbKey) }
        function inClose(b, x, y) {
            return removable(b) && x >= b.x + b.width - closeSize && x <= b.x + b.width && y >= b.y && y <= b.y + closeSize
        }
        function reset() { dragBox = null; dropBox = null; dragging = false; closeArmed = false }
        onVisibleChanged: { reset(); hoverBox = null; closeHot = false }

        Rectangle {  // 滑鼠所在的框框
            visible: arr.hoverBox !== null && !arr.dragging
            x: arr.hoverBox ? arr.hoverBox.x - 2 : 0
            y: arr.hoverBox ? arr.hoverBox.y - 2 : 0
            width: arr.hoverBox ? arr.hoverBox.width + 4 : 0
            height: arr.hoverBox ? arr.hoverBox.height + 4 : 0
            radius: 8
            color: "transparent"
            border.color: rootWin.cAccent
            border.width: 1
        }
        Rectangle {  // 放開會插在這裡
            objectName: arr.cinema ? "cinemaTbDropMark" : "normalTbDropMark"
            visible: arr.dragging && arr.dropBox !== null && arr.dropBox !== arr.dragBox
            width: 3
            radius: 1.5
            color: rootWin.cAccent
            x: arr.dropBox ? (arr.dropAfter ? arr.dropBox.x + arr.dropBox.width + arr.flow.spacing / 2 : arr.dropBox.x - arr.flow.spacing / 2) - 1.5 : 0
            y: arr.dropBox ? arr.dropBox.y : 0
            height: arr.dropBox ? arr.dropBox.height : 0
        }
        Rectangle {  // 拖曳中的框框
            visible: arr.dragging && arr.dragBox !== null
            width: arr.dragBox ? arr.dragBox.width : 0
            height: arr.dragBox ? arr.dragBox.height : 0
            x: arr.curX - width / 2
            y: arr.curY - height / 2
            radius: 7
            color: rootWin.withAlpha(rootWin.cAccentDeep, 0.35)
            border.color: rootWin.cAccent
            border.width: 1
        }
        Rectangle {  // ×（框框右上角，滑鼠在這個框框上才出現）
            objectName: arr.cinema ? "cinemaTbClose" : "normalTbClose"
            visible: !arr.dragging && arr.removable(arr.hoverBox)
            width: arr.closeSize
            height: arr.closeSize
            radius: width / 2
            x: arr.hoverBox ? arr.hoverBox.x + arr.hoverBox.width - width : 0
            y: arr.hoverBox ? arr.hoverBox.y : 0
            color: arr.closeHot ? rootWin.cDanger : rootWin.withAlpha(rootWin.cDanger, 0.82)
            border.color: "white"
            border.width: 1
            Text {
                anchors.centerIn: parent
                text: "×"
                color: "white"
                font.pixelSize: Math.max(11, parent.height - 4)
                font.bold: true
            }
        }
        MouseArea {
            id: arrMouse
            anchors.fill: parent
            hoverEnabled: true
            preventStealing: true
            acceptedButtons: Qt.LeftButton
            cursorShape: arr.dragging ? Qt.ClosedHandCursor : (arr.closeHot ? Qt.PointingHandCursor : (arr.hoverBox ? Qt.OpenHandCursor : Qt.ArrowCursor))
            onPositionChanged: function(mouse) {
                arr.curX = mouse.x
                arr.curY = mouse.y
                if (!pressed) {
                    arr.hoverBox = arr.boxAt(mouse.x, mouse.y)
                    arr.closeHot = arr.inClose(arr.hoverBox, mouse.x, mouse.y)
                    return
                }
                if (arr.dragBox === null || arr.closeArmed) return
                if (!arr.dragging && Math.abs(mouse.x - arr.pressX) + Math.abs(mouse.y - arr.pressY) >= 6)
                    arr.dragging = true
                if (arr.dragging) {
                    var t = arr.nearestBox(mouse.x, mouse.y)
                    arr.dropBox = t
                    arr.dropAfter = t !== null && mouse.x > t.x + t.width / 2
                }
            }
            onPressed: function(mouse) {
                arr.reset()
                arr.pressX = mouse.x
                arr.pressY = mouse.y
                var b = arr.boxAt(mouse.x, mouse.y)
                if (b !== null && arr.inClose(b, mouse.x, mouse.y)) { arr.closeArmed = true; arr.dragBox = b; return }
                if (b !== null) { arr.dragBox = b; return }
                if (arr.cinema && !rootWin.isMax) rootWin.startSystemMove()
            }
            onReleased: function(mouse) {
                var b = arr.dragBox
                if (arr.closeArmed && b !== null && arr.inClose(b, mouse.x, mouse.y)) {
                    var key = b.tbKey
                    arr.reset()
                    arr.hoverBox = null
                    bridge.hideToolbarItem(arr.cinema, key)
                    return
                }
                if (arr.dragging && b !== null && arr.dropBox !== null && arr.dropBox !== b) {
                    var keys = rootWin.moveTbKey(arr.flow, b.tbKey, arr.dropBox.tbKey, arr.dropAfter)
                    arr.reset()
                    if (keys !== null) {
                        rootWin.applyTbOrder(arr.flow, arr.fixedFirst, keys)
                        bridge.setToolbarOrder(arr.cinema, keys)
                    }
                    return
                }
                if (!arr.dragging && b !== null && b.tbKey === "lock")
                    rootWin.toolbarUnlocked = false
                arr.reset()
            }
            onExited: if (!pressed) { arr.hoverBox = null; arr.closeHot = false }
        }
    }

    // v3.39：工具列框框的順序。defaultKeys＝QML 裡寫的出廠順序（Flow 建好時記下）；saved＝使用者排過的順序。
    // 不在 saved 裡的框框（新版本加的）放在出廠順序裡它前一個框框的後面。用 QQuickItem::stackAfter（QML 叫不到，經 bridge.stackItemAfter）換子項目順序，Flow 會照新順序排。
    function tbBoxes(flow) {
        var out = []
        for (var i = 0; i < flow.children.length; ++i) {
            var c = flow.children[i]
            if (c.tbKey !== undefined && c.tbKey !== "") out.push(c)
        }
        return out
    }
    function tbKeysOf(flow) {
        var b = tbBoxes(flow), out = []
        for (var i = 0; i < b.length; ++i) out.push(b[i].tbKey)
        return out
    }
    function initTbOrder(flow, fixedFirst, saved) {
        flow.defaultKeys = tbKeysOf(flow)
        applyTbOrder(flow, fixedFirst, saved)
    }
    function applyTbOrder(flow, fixedFirst, saved) {
        var list = []
        if (saved) for (var s = 0; s < saved.length; ++s) list.push(String(saved[s]))
        var sig = JSON.stringify(list)
        if (!flow.defaultKeys || flow.defaultKeys.length === 0 || sig === flow.appliedOrder) return
        flow.appliedOrder = sig
        var boxes = tbBoxes(flow), byKey = {}
        for (var i = 0; i < boxes.length; ++i) byKey[boxes[i].tbKey] = boxes[i]
        var def = flow.defaultKeys, res = []
        var src = list.length > 0 ? list : def
        for (i = 0; i < src.length; ++i) if (byKey[src[i]] !== undefined && res.indexOf(src[i]) < 0) res.push(src[i])
        for (i = 0; i < def.length; ++i) {
            if (res.indexOf(def[i]) >= 0) continue
            var pos = 0
            for (var j = i - 1; j >= 0; --j) {
                var q = res.indexOf(def[j])
                if (q >= 0) { pos = q + 1; break }
            }
            res.splice(pos, 0, def[i])
        }
        if (res.length === 0) return
        if (fixedFirst) bridge.stackItemAfter(byKey[res[0]], fixedFirst)
        else if (flow.children[0] !== byKey[res[0]]) bridge.stackItemBefore(byKey[res[0]], flow.children[0])
        for (i = 1; i < res.length; ++i) bridge.stackItemAfter(byKey[res[i]], byKey[res[i - 1]])
    }
    // 把 key 搬到 targetKey 的前面／後面，回傳新的完整順序（含現在沒顯示的框框，它們的相對位置不變）
    function moveTbKey(flow, key, targetKey, after) {
        var keys = tbKeysOf(flow)
        var from = keys.indexOf(key)
        if (from < 0 || key === targetKey) return null
        keys.splice(from, 1)
        var t = keys.indexOf(targetKey)
        if (t < 0) return null
        keys.splice(after ? t + 1 : t, 0, key)
        return keys
    }
    function tbRemovable(cinema, key) {
        var list = cinema ? bridge.cinemaTbRemovable : bridge.normalTbRemovable
        return list.indexOf(key) >= 0
    }

    component StitchPillBtn: Button {
        id: spBtn
        property string labelText: ""
        property string tipText: ""
        property bool activeState: false
        property bool hasCustomBorder: false
        property color customBorder: rootWin.cBorder
        property int fontPx: bridge.effFontToolbar

        enabled: !bridge.isClickThrough
        implicitHeight: rootWin.ctrlH
        ToolTip.visible: hovered && tipText.length > 0
        ToolTip.delay: 380
        ToolTip.text: tipText

        background: Rectangle {
            radius: 7
            color: spBtn.activeState
                   ? (spBtn.hovered ? rootWin.cAccent : rootWin.cAccentDeep)
                   : (spBtn.hovered ? rootWin.cBgPillHover : rootWin.cBgPill)
            border.color: spBtn.hasCustomBorder
                          ? spBtn.customBorder
                          : (spBtn.activeState ? rootWin.cAccent : (spBtn.hovered ? rootWin.cAccent : rootWin.cBorder))
            border.width: 1
        }
        contentItem: Text {
            id: spLbl
            text: spBtn.labelText
            color: spBtn.activeState ? rootWin.cAccentText : rootWin.cTextPrimary
            font.family: "Microsoft JhengHei UI"
            font.pixelSize: spBtn.fontPx
            font.bold: spBtn.activeState
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
        }
    }

    // --- v3.39.3（#68）提示列的按鈕：顏色一律用配色表 ---
    // 以前是沒指定顏色的 Button，字和底跟著 Windows 的淺色／深色走：Windows 淺色時深色字壓在深色提示列上看不到。
    // primary＝主要動作（強調色底）；其餘是有框的次要按鈕。主視窗裡不要再放沒有 contentItem 的 Button（test_3393 會擋）。
    component HintBtn: Button {
        id: hintBtn
        property bool primary: false
        font.family: "Microsoft JhengHei UI"
        font.pixelSize: Math.max(12, bridge.effFontToolbar)
        leftPadding: 12
        rightPadding: 12
        topPadding: 4
        bottomPadding: 4
        background: Rectangle {
            radius: 7
            // 主要按鈕固定用 accent 底（accent_text 在五種配色上對比都 ≥ 6；accent_deep 在北歐配色只有 3.8）
            color: hintBtn.primary ? rootWin.cAccent : (hintBtn.hovered ? rootWin.cBgPillHover : rootWin.cBgPill)
            border.color: hintBtn.hovered ? rootWin.cTextPrimary : (hintBtn.primary ? rootWin.cAccent : rootWin.cTextSecondary)
            border.width: 1
        }
        contentItem: Text {
            text: hintBtn.text
            color: hintBtn.primary ? rootWin.cAccentText : rootWin.cTextPrimary
            font: hintBtn.font
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
        }
    }

    // --- v3.37 字幕可以用滑鼠反白（兩種模式）---
    // 疊在字幕文字上面、看不見的唯讀文字框（同樣的字、字型、換行），只有游標正好在「字上」時才接滑鼠：
    // 按在字上＝反白（雙擊選一個詞）；按在字旁邊的空白＝跟以前一樣（電影模式拖曳視窗、一般模式捲動、右鍵選單）。
    // 移動視窗的區域跟可以反白的區域要分清楚
    component SelText: TextEdit {
        id: selEd
        property var src: parent
        property string plain: ""
        property int px: 14
        property bool bold: false
        property bool rtl: false
        // 高度用自己排出來的字高（不跟底下那行字的版面高度綁：版面晚一個畫面才更新時反白層才不會被截掉）
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        height: contentHeight
        text: (rtl && plain.length > 0 ? "\u200f" : "") + plain
        textFormat: TextEdit.PlainText
        readOnly: true
        selectByMouse: true
        persistentSelection: false
        activeFocusOnPress: true
        enabled: !bridge.isClickThrough && plain.length > 0
        color: "transparent"
        selectedTextColor: "transparent"
        selectionColor: rootWin.withAlpha(rootWin.cAccent, 0.40)
        // 字型逐項綁（整個 font 綁到底下那行字不會跟著自適應字級更新，反白會對不上）
        font.family: bridge.subtitleFontFamily
        font.pixelSize: px
        font.bold: bold
        wrapMode: TextEdit.WordWrap
        horizontalAlignment: rootWin.isCinema ? TextEdit.AlignHCenter : (rtl ? TextEdit.AlignRight : TextEdit.AlignLeft)
        cursorDelegate: Item {}
        function overGlyph(x, y) {
            if (!enabled || !visible || !src.visible || length === 0 || x < 0 || y < 0 || x > width || y > height)
                return false
            var r = positionToRectangle(positionAt(x, y))
            if (y < r.y - 1 || y > r.y + r.height + 1)
                return false
            return Math.abs(x - r.x) <= Math.max(4, font.pixelSize * 0.62)
        }
        containmentMask: QtObject { function contains(p: point): bool { return selEd.overGlyph(p.x, p.y) } }
        onSelectedTextChanged: if (selectedText.length > 0) rootWin.lookupText = selectedText.replace(/\u200f/g, "")
    }

    // --- 共用 1% 透視度滑桿元件（主視窗與電影字幕工具列共用，各自記憶模式透視值） ---
    component OpacityControl: Rectangle {
        id: opCtrl
        property int barHeight: rootWin.ctrlH
        property int fontPx: Math.max(10, bridge.effFontToolbar - 1)
        property int sliderW: 70

        implicitHeight: barHeight
        implicitWidth: Math.max(122, tmOpacity.width + sliderW + 24)
        radius: 7
        color: rootWin.cBgPill
        border.color: (opHover.hovered || sldOp.pressed) ? rootWin.cAccent : rootWin.cBorder
        border.width: 1
        opacity: bridge.isClickThrough ? 0.45 : 1.0

        HoverHandler { id: opHover }
        WheelHandler {
            enabled: !bridge.isClickThrough
            acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
            onWheel: function(ev) {
                var step = ev.angleDelta.y > 0 ? 1 : -1
                bridge.setQuickOpacityPct(Math.max(0, Math.min(100, bridge.overlayOpacityPct + step)))
                ev.accepted = true
            }
        }
        ToolTip.visible: opHover.hovered && !sldOp.pressed
        ToolTip.delay: 350
        ToolTip.text: rootWin.tx("背景透視度：") + bridge.overlayOpacityPct + rootWin.tx("%（拖曳或滾動滾輪以每 1% 調整；此模式數值將自動記憶）")

        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 7
            anchors.rightMargin: 7
            spacing: 5

            Text {
                text: rootWin.tx("底 ") + bridge.overlayOpacityPct + "%"
                color: rootWin.cTextPrimary
                font.family: "Microsoft JhengHei UI"
                font.pixelSize: opCtrl.fontPx
                font.bold: true
                Layout.minimumWidth: tmOpacity.width
            }

            Slider {
                id: sldOp
                Layout.fillWidth: true
                Layout.preferredWidth: opCtrl.sliderW
                implicitHeight: Math.max(18, opCtrl.barHeight - 6)
                enabled: !bridge.isClickThrough
                from: 0
                to: 100
                stepSize: 1
                snapMode: Slider.SnapAlways
                live: true
                value: bridge.overlayOpacityPct

                Connections {
                    target: bridge
                    function onPrefsChanged() {
                        if (!sldOp.pressed && Math.round(sldOp.value) !== bridge.overlayOpacityPct) {
                            sldOp.value = bridge.overlayOpacityPct
                        }
                    }
                }
                onMoved: bridge.setQuickOpacityPct(Math.round(value))

                background: Rectangle {
                    x: sldOp.leftPadding
                    y: sldOp.topPadding + sldOp.availableHeight / 2 - height / 2
                    width: sldOp.availableWidth
                    height: 4
                    radius: 2
                    color: rootWin.cBorder
                    Rectangle {
                        width: sldOp.visualPosition * parent.width
                        height: parent.height
                        radius: 2
                        color: rootWin.cAccent
                    }
                }
                handle: Rectangle {
                    x: sldOp.leftPadding + sldOp.visualPosition * (sldOp.availableWidth - width)
                    y: sldOp.topPadding + sldOp.availableHeight / 2 - height / 2
                    width: 11
                    height: 11
                    radius: 6
                    color: rootWin.cTextPrimary
                    border.color: rootWin.cAccent
                    border.width: 1.5
                }
            }
        }
    }

    // --- 電影工具列：緊湊型 −／數值／+ 調整器（支援滾輪；可選擇數值是否可直接輸入）---
    component CinStepper: Rectangle {
        id: stp
        property string label: ""
        property string valueText: ""
        property string tipText: ""
        property bool editable: false
        property int inputMin: 0
        property int inputMax: 999
        property int barHeight: rootWin.cinH
        property int fontPx: rootWin.cinFontPx
        signal stepDown()
        signal stepUp()
        signal valueEntered(int val)

        implicitHeight: barHeight
        implicitWidth: stpRow.implicitWidth + 10
        radius: 7
        color: rootWin.cBgPill
        border.color: stpHover.hovered ? rootWin.cAccent : rootWin.cBorder
        border.width: 1
        enabled: !bridge.isClickThrough
        opacity: bridge.isClickThrough ? 0.45 : 1.0

        HoverHandler { id: stpHover }
        WheelHandler {
            acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
            onWheel: function(ev) {
                if (ev.angleDelta.y > 0) stp.stepUp(); else stp.stepDown()
                ev.accepted = true
            }
        }
        ToolTip.visible: stpHover.hovered && tipText.length > 0
        ToolTip.delay: 350
        ToolTip.text: tipText

        Row {
            id: stpRow
            anchors.centerIn: parent
            spacing: 2
            Text {
                text: stp.label
                color: rootWin.cTextSecondary
                font.family: "Microsoft JhengHei UI"
                font.pixelSize: stp.fontPx
                anchors.verticalCenter: parent.verticalCenter
            }
            Button {
                id: stpMinus
                height: stp.barHeight - 4
                implicitWidth: 16
                padding: 0
                anchors.verticalCenter: parent.verticalCenter
                onClicked: stp.stepDown()
                background: Rectangle { radius: 4; color: stpMinus.hovered ? rootWin.cAccentDeep : "transparent" }
                contentItem: Text {
                    text: "−"; color: rootWin.cTextPrimary; font.pixelSize: stp.fontPx; font.bold: true
                    horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
                }
            }
            Text {
                visible: !stp.editable
                text: stp.valueText
                color: rootWin.cTextPrimary
                font.family: "Microsoft JhengHei UI"
                font.pixelSize: stp.fontPx
                font.bold: true
                anchors.verticalCenter: parent.verticalCenter
            }
            TextField {
                id: stpInput
                visible: stp.editable
                width: 34
                height: stp.barHeight - 4
                anchors.verticalCenter: parent.verticalCenter
                padding: 0
                text: stp.valueText
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
                color: rootWin.cTextPrimary
                font.family: "Microsoft JhengHei UI"
                font.pixelSize: stp.fontPx
                font.bold: true
                selectByMouse: true
                validator: IntValidator { bottom: stp.inputMin; top: stp.inputMax }
                background: Rectangle {
                    radius: 4
                    color: rootWin.withAlpha(rootWin.cBgHeader, 0.9)
                    border.color: stpInput.activeFocus ? rootWin.cAccent : rootWin.cBorderSubtle
                    border.width: 1
                }
                onEditingFinished: {
                    var v = parseInt(text)
                    if (!isNaN(v)) stp.valueEntered(v)
                    text = Qt.binding(function() { return stp.valueText })
                }
            }
            Button {
                id: stpPlus
                height: stp.barHeight - 4
                implicitWidth: 16
                padding: 0
                anchors.verticalCenter: parent.verticalCenter
                onClicked: stp.stepUp()
                background: Rectangle { radius: 4; color: stpPlus.hovered ? rootWin.cAccentDeep : "transparent" }
                contentItem: Text {
                    text: "+"; color: rootWin.cTextPrimary; font.pixelSize: stp.fontPx; font.bold: true
                    horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
                }
            }
        }
    }

    // --- 共用準心視窗鎖定按鈕 ---
    component CrosshairButton: Rectangle {
        id: pickBox
        property int btnSize: rootWin.ctrlH
        implicitWidth: btnSize
        implicitHeight: btnSize
        radius: 7
        color: bridge.isPickingWindow
               ? rootWin.withAlpha(rootWin.cAccentDeep, 0.35)
               : (pickArea.containsMouse ? rootWin.cBgPillHover : (bridge.hasLockedWindow ? rootWin.withAlpha(rootWin.cAccentDeep, 0.22) : rootWin.cBgPill))
        border.color: (bridge.isPickingWindow || bridge.hasLockedWindow) ? rootWin.cAccent : rootWin.cBorder
        border.width: (bridge.isPickingWindow || bridge.hasLockedWindow) ? 1.5 : 1
        opacity: bridge.isClickThrough ? 0.45 : 1.0
        ToolTip.visible: pickArea.containsMouse && !bridge.isPickingWindow
        ToolTip.delay: 350
        ToolTip.text: rootWin.tx("拖曳準心到任一螢幕視窗放開（如 Chrome / YouTube / Teams）即可鎖定該視窗聲音與辨識講者")

        Item {
            anchors.centerIn: parent
            width: Math.max(14, parent.width - 9)
            height: width
            readonly property color ringColor: (bridge.isPickingWindow || bridge.hasLockedWindow) ? rootWin.cAccent : rootWin.cTextPrimary

            Rectangle {
                anchors.centerIn: parent
                width: Math.round(parent.width * 0.68)
                height: width
                radius: width / 2
                color: "transparent"
                border.color: parent.ringColor
                border.width: 1.5
            }
            Rectangle { anchors.centerIn: parent; width: parent.width; height: 1.5; color: parent.ringColor }
            Rectangle { anchors.centerIn: parent; width: 1.5; height: parent.height; color: parent.ringColor }
            Rectangle { anchors.centerIn: parent; width: 4; height: 4; radius: 2; color: rootWin.cBgPill }
            Rectangle { anchors.centerIn: parent; width: 2.2; height: 2.2; radius: 1.5; color: parent.ringColor }
        }

        MouseArea {
            id: pickArea
            anchors.fill: parent
            enabled: !bridge.isClickThrough
            hoverEnabled: true
            preventStealing: true
            cursorShape: bridge.isPickingWindow ? Qt.CrossCursor : Qt.PointingHandCursor
            onPressed: function(mouse) { if (mouse.button === Qt.LeftButton) bridge.startCrosshairPick() }
            onPositionChanged: { if (bridge.isPickingWindow) bridge.updateCrosshairPick() }
            onReleased: bridge.finishCrosshairPick()
            onCanceled: bridge.cancelCrosshairPick()
        }
    }

    // 測量單行按鈕與下拉選單所需最小寬高，確保不裁切文字
    TextMetrics { id: tmSource; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; text: rootWin.tx("🎯 鎖定視窗") }
    TextMetrics { id: tmSrcLang; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; text: rootWin.tx("自動偵測") }
    TextMetrics { id: tmDstLang; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; text: rootWin.tx("繁體中文") }
    TextMetrics { id: tmEngine; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; text: "LM Studio" }
    TextMetrics { id: tmOnline; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; text: "Google Web" }
    TextMetrics { id: tmSkin; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; text: rootWin.tx("🎨 曜石演播") }
    TextMetrics { id: tmStart; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; font.bold: true; text: rootWin.tx("▶ 開始翻譯") }
    TextMetrics { id: tmAbort; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; font.bold: true; text: rootWin.tx("⛔ 中斷") }
    TextMetrics { id: tmWait; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; font.bold: true; text: rootWin.tx("⏳ 準備中 100%") }
    TextMetrics { id: tmCinema; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; text: rootWin.tx("🎬 電影模式") }
    TextMetrics { id: tmAutoFit; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; text: rootWin.tx("🔠 自適") }
    TextMetrics { id: tmOpacity; font.family: "Microsoft JhengHei UI"; font.pixelSize: Math.max(11, bridge.effFontToolbar - 1); font.bold: true; text: rootWin.tx("底 100%") }
    TextMetrics { id: tmTopMost; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; text: rootWin.wider(rootWin.tx("📌 置頂中"), rootWin.tx("📌 置頂")) }
    TextMetrics { id: tmLock; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; text: rootWin.wider(rootWin.tx("🔓 穿透"), rootWin.tx("🔒 解鎖")) }
    TextMetrics { id: tmSpeakers; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; text: rootWin.tx("👥 語者 (12)") }
    TextMetrics { id: tmHist; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; text: rootWin.tx("📜 紀錄") }

    property bool _uiReady: false
    // v3.73 (#97)：開窗時工具列（Flow）還沒排版，minWinH 先是排成一直列的高度（約 610），
    // onCompleted 把 height 設成它 → 綁定斷了，排好後 minWinH 掉回 ~240 視窗卻停在 610，切模式就把 610 存成使用者的高度。
    // 開窗後到使用者自己改大小（或切模式）之前，minWinH 變小時回到存起來的高度。
    property int _restoreH: 0
    property bool _ownH: false
    function _setH(h) { _ownH = true; height = h; _ownH = false }
    function _applyRestoreH() { if (_restoreH > 0 && !isMax) _setH(Math.max(minWinH, _restoreH)) }
    readonly property bool isMax: rootWin.visibility === Window.Maximized
    readonly property int ctrlH: Math.max(28, bridge.effFontToolbar + 14)
    readonly property int winBtnW: Math.max(30, bridge.effFontToolbar + 16)
    // 子項目排成一列時的寬度（Flow 不設寬度時不會換行，這裡自行加總可見子項目）
    function flowNaturalW(f) {
        var w = 0, n = 0
        for (var i = 0; i < f.children.length; ++i) {
            var c = f.children[i]
            if (c.visible && c.width > 0) { w += c.width; n++ }
        }
        return Math.ceil(w + Math.max(0, n - 1) * f.spacing)
    }
    // 控制列隱藏（電影模式）時寬度為 0：以單排寬度計算，避免切回一般模式瞬間每項各占一行、把最小高度撐大
    function clusterW(f) {
        var natural = flowNaturalW(f)
        if (!controlDeck.visible || controlDeck.width < ctrlH + 10) return natural
        return Math.min(natural, Math.max(ctrlH, controlDeck.width - 10))
    }
    // v3.9.0：最小寬度＝標題列右側按鈕群＋可讀的狀態膠囊（控制列各群組會自行換行）
    readonly property int minReadableW: Math.max(520, Math.ceil(Math.max(tmSource.width + 44, tmStart.width + 26, tmWait.width + 26) + 60),
                                                 Math.ceil(hdrRight.implicitWidth + 18 + 8 + 96))
    readonly property int minReadableH: Math.max(220, Math.ceil((headerCard.implicitHeight + controlDeck.implicitHeight) + bridge.effFontOrig + bridge.effFontZh + footerRow.implicitHeight + 90))
    readonly property int minWinW: isCinema ? 340 : minReadableW
    // 電影模式維持 340×64；工具列換行成多排時才加高（邊距 10＋間距 4＋至少一行字幕 16）
    // v3.9.0：不可直接讀 cinemaToolbarCard.implicitHeight——工具列尚未排版（以電影模式啟動、或執行中才打開工具列）時
    // Flow 寬度為 0、每項各占一行（~294），取得寬度後到 Flow 重新排版前仍是舊值，會把視窗撐成 ~324 並被存檔。
    // 改以視窗寬度自行模擬 Flow 換行（電影模式：版面邊距 5×2＋Flow 邊距 4×2＝18）
    function flowWrappedH(f, availW) {
        var x = 0, rowH = 0, h = 0
        for (var i = 0; i < f.children.length; ++i) {
            var c = f.children[i]
            if (!c.visible || c.width <= 0 || c.height <= 0) continue
            if (x > 0 && x + c.width > availW) { h += rowH + f.spacing; x = 0; rowH = 0 }
            x += c.width + f.spacing
            rowH = Math.max(rowH, c.height)
        }
        return Math.ceil(h + rowH)
    }
    readonly property int cinemaToolbarH: flowWrappedH(cinemaFlow, rootWin.width - 18) + 8
    readonly property int minWinH: isCinema ? Math.max(64, (cinemaToolbarCard.visible ? cinemaToolbarH + 4 : 0) + 26) : minReadableH

    // 閉迴路實測內容高度自適應字級控制器（一般模式 & 電影模式皆支援）
    property int autoFitZh: bridge.effFontZh
    // v3.38.1（#65）：一般模式和電影模式各記各的自動縮放字級。以前共用一個：電影模式一兩句把字放大到 43，
    // 切回一般模式八句從 43 開始，放不下就只看到最新的六句。
    property int autoFitNormalZh: 0
    property int autoFitCinemaZh: 0
    onIsCinemaChanged: {
        _restoreH = 0
        toolbarUnlocked = false
        if (isCinema) {
            autoFitNormalZh = autoFitZh
            autoFitZh = autoFitCinemaZh > 0 ? autoFitCinemaZh : bridge.effFontZh
        } else {
            autoFitCinemaZh = autoFitZh
            autoFitZh = autoFitNormalZh > 0 ? autoFitNormalZh : bridge.effFontZh
        }
        rejectedUpZh = 999
        scheduleAutoFit(false, false)
    }
    // v3.38.1（#65）：放不下時縮小要等的時間不再被之後的更新一直往後延（字幕一直更新時本來可能一直輪不到）
    property double autoFitDueMs: 0
    function armAutoFit(ms, keep) {
        if (keep && autoFitTimer.running) return
        autoFitTimer.interval = ms
        autoFitTimer.restart()
        autoFitDueMs = Date.now() + ms
    }
    property int rejectedUpZh: 999
    property double lastLayoutResetMs: Date.now()
    property double lastGrowAdjustMs: 0
    readonly property int minFitFloor: isCinema ? 11 : 13
    readonly property int maxWidthCapZh: Math.max(minFitFloor, Math.floor(subViewport.width / (isCinema ? 9 : 11)))
    readonly property int activeFontZh: bridge.fontAutoFit ? Math.max(minFitFloor, Math.min(64, Math.min(maxWidthCapZh, autoFitZh))) : bridge.effFontZh
    readonly property int activeFontOrig: bridge.fontAutoFit ? Math.max(9, Math.round(activeFontZh * 0.62)) : bridge.effFontOrig

    // v3.13：電影模式手動字級（自適應關閉）＝以字型為主：字放不下就讓視窗長高（不超出螢幕），不再把字切掉
    function fitCinemaWindow() {
        if (!_uiReady || !isCinema || bridge.fontAutoFit || isMax || subtitleList.count <= 0) return
        if (rootWin.cinFade > 0.001 && rootWin.cinFade < 0.999) return  // 工具列淡入淡出途中版面還在動，停下來再算
        // v3.20.1：工具列淡出時會讓出位置；手動字級要連工具列出現時的空間一起算，不然每次滑鼠移入視窗都長高一次
        var tbFull = rootWin.ctb.visible ? cinemaToolbarCard.implicitHeight + studioMainLayout.spacing : 0
        var tbNow = cinemaToolbarCard.visible ? cinemaToolbarCard.height + studioMainLayout.spacing : 0
        var over = Math.ceil(subtitleList.contentHeight - (subViewport.height - 2 - Math.max(0, tbFull - tbNow)))
        if (over > 0) bridge.ensureCinemaHeight(rootWin.height + over + 2)
    }

    function scheduleAutoFit(isContentUpdate, isInterimUpdate) {
        fitCinemaWindow()
        if (!_uiReady || !bridge.fontAutoFit) return
        var mode = bridge.fontAutoFitMode
        if (!isContentUpdate) {
            lastLayoutResetMs = Date.now()
            rejectedUpZh = 999
            armAutoFit(24, false)
            return
        }
        var overflow = subtitleList.contentHeight > subViewport.height - 2
        if (mode === "resize_only") {
            if (overflow) armAutoFit(40, true)
            return
        }
        if (mode === "balanced") {
            if (isInterimUpdate && !overflow) {
                return
            }
            armAutoFit(180, overflow)
            return
        }
        armAutoFit(28, overflow)
    }

    function runAutoFit() {
        if (!_uiReady || !bridge.fontAutoFit) return
        if (subtitleList.count <= 0 || subViewport.height <= 30 || subViewport.width <= 120) return

        var ch = subtitleList.contentHeight
        var vh = subViewport.height
        if (ch <= 0) return

        var mode = bridge.fontAutoFitMode
        var now = Date.now()
        var inResizeGrace = (now - lastLayoutResetMs) < 1600
        var slots = Math.max(1, bridge.maxVisibleLines)
        var targetH = (subtitleList.count >= slots)
                      ? (vh - 4)
                      : ((vh - 4) * Math.max(0.35, subtitleList.count / slots))

        if (ch > vh - 2 || (subtitleList.count < slots && mode !== "resize_only" && ch > targetH * 1.15)) {
            if (autoFitZh > minFitFloor) {
                rejectedUpZh = Math.min(rejectedUpZh, autoFitZh)
                var stepDown = Math.max(1, Math.min(6, Math.ceil((ch - targetH) / 50)))
                autoFitZh = Math.max(minFitFloor, autoFitZh - stepDown)
                armAutoFit(24, false)
            }
            return
        }

        if (mode === "resize_only" && !inResizeGrace) {
            return
        }

        var growRatioThreshold = (mode === "realtime" || inResizeGrace) ? 0.90 : 0.76
        if (mode === "balanced" && !inResizeGrace && (now - lastGrowAdjustMs) < 3500) {
            return
        }

        if (ch < targetH * growRatioThreshold) {
            var nextCap = Math.min(64, maxWidthCapZh, rejectedUpZh - 1)
            if (autoFitZh < nextCap) {
                var gapRatio = targetH / Math.max(20, ch)
                var estGain = Math.max(1, Math.round(autoFitZh * Math.min(0.30, (gapRatio - 1.0) * 0.60)))
                var nextZh = Math.min(nextCap, autoFitZh + estGain)
                if (nextZh > autoFitZh) {
                    autoFitZh = nextZh
                    lastGrowAdjustMs = now
                    armAutoFit(24, false)
                }
            }
        }
    }

    Timer {
        id: autoFitTimer
        interval: 24
        repeat: false
        onTriggered: rootWin.runAutoFit()
    }

    minimumWidth: minWinW
    minimumHeight: minWinH

    x: bridge.initialX
    y: bridge.initialY
    width: Math.max(minWinW, bridge.initialW)
    height: Math.max(minWinH, bridge.initialH)

    Component.onCompleted: {
        x = bridge.initialX
        y = bridge.initialY
        width = Math.max(minWinW, bridge.initialW)
        _restoreH = bridge.initialH
        _setH(Math.max(minWinH, bridge.initialH))
        _uiReady = true
        if (!bridge.subtitleMode && bridge.initialMaximized) {
            rootWin.showMaximized()
        }
        scheduleAutoFit(false, false)
    }

    onMinWinWChanged: {
        if (_uiReady && !isMax && !isCinema && width < minWinW) width = minWinW
    }
    onMinWinHChanged: {
        if (!_uiReady || isMax) return
        // 等 minimumHeight 的綁定也換成新值再設（先設會被舊的最小高度擋住，真的 Windows 視窗上就是這樣）
        if (_restoreH > 0) Qt.callLater(_applyRestoreH)
        else if (height < minWinH) height = minWinH
    }


    onVisibilityChanged: function(vis) {
        if (_uiReady && (vis === Window.Maximized || vis === Window.Windowed)) {
            if (!isCinema) {
                bridge.setWindowMaximized(vis === Window.Maximized)
            }
            scheduleAutoFit(false, false)
        }
    }

    onXChanged: if (_uiReady && visibility === Window.Windowed) bridge.scheduleSaveGeometry(x, y, width, height)
    onYChanged: if (_uiReady && visibility === Window.Windowed) bridge.scheduleSaveGeometry(x, y, width, height)
    onWidthChanged: if (_uiReady && visibility === Window.Windowed) bridge.scheduleSaveGeometry(x, y, width, height)
    onHeightChanged: {
        if (_uiReady && !_ownH && _restoreH > 0 && Math.abs(height - Math.max(minWinH, _restoreH)) > 2) _restoreH = 0
        if (_uiReady && visibility === Window.Windowed) bridge.scheduleSaveGeometry(x, y, width, height)
    }

    // v3.71.1：拉邊框調整大小；Qt 說開始不了就記一行（實際發生過拉不動，以前沒有任何紀錄）
    function edgeResize(edges) {
        if (!rootWin.startSystemResize(edges)) bridge.noteSystemResizeFailed(edges)
    }

    onClosing: function(close) {
        close.accepted = false
        bridge.requestClose()
    }

    Connections {
        target: bridge
        function onPrefsChanged() {
            if (!bridge.fontAutoFit) {
                rootWin.autoFitZh = bridge.effFontZh
            }
            rootWin.scheduleAutoFit(false, false)
        }
    }

    Connections {
        target: subtitleModel
        function onRowsInserted() { rootWin.scheduleAutoFit(true, false) }
        function onRowsRemoved() { rootWin.scheduleAutoFit(true, false) }
        function onDataChanged() { rootWin.scheduleAutoFit(true, true) }
    }

    // --- 主框架表面 ---
    Rectangle {
        id: frameRect
        anchors.fill: parent
        anchors.margins: (rootWin.isMax || rootWin.isCinema) ? 0 : 4
        radius: rootWin.isMax ? 0 : (rootWin.isCinema ? 12 : 14)

        property bool cinemaHovered: cinemaHover.hovered
        color: rootWin.withAlpha(rootWin.cBgBase, rootWin.effOpacity)
        border.color: bridge.isClickThrough
                      ? rootWin.cSecondary
                      : (rootWin.isCinema
                         ? (cinemaHover.hovered ? rootWin.withAlpha(rootWin.cAccent, 0.72) : rootWin.withAlpha(rootWin.cBorder, Math.min(0.42, Math.max(0.08, bridge.overlayOpacity)) * rootWin.cinFade))
                         : rootWin.withAlpha(rootWin.cBorder, Math.max(0.28, bridge.overlayOpacity)))
        border.width: rootWin.isMax ? 0 : (bridge.isClickThrough ? 1.5 : 1)

        HoverHandler { id: cinemaHover }

        // 全視窗底層拖曳區域：一般模式空白處可拖曳與連點兩下切換最大化；電影模式下配合 subViewport 拖曳層可全區域移動
        MouseArea {
            anchors.fill: parent
            z: 0
            acceptedButtons: Qt.LeftButton
            enabled: !bridge.isClickThrough
            cursorShape: rootWin.isCinema ? Qt.SizeAllCursor : Qt.ArrowCursor
            onPressed: if (!rootWin.isMax) rootWin.startSystemMove()
            onDoubleClicked: {
                if (!rootWin.isCinema) {
                    bridge.toggleMaximize()
                }
            }
        }

        // --- 主版面配置（一般 Studio HUD / 電影模式共用容器） ---
        ColumnLayout {
            id: studioMainLayout
            anchors.fill: parent
            anchors.margins: rootWin.isCinema ? 5 : 10
            spacing: rootWin.isCinema ? 4 : 7
            z: 2

            // ================================================================
            // 電影模式專屬工具列（預設常駐顯示；於上方留白與字框間皆可拖曳；項目可於設定自由增減）
            // ================================================================
            Rectangle {
                id: cinemaToolbarCard
                objectName: "cinemaToolbarCard"
                // v3.20.1：滑鼠離開、工具列淡出後讓出位置（以前只是變透明，位置還占著，字幕縮在下面）。
                // 高度跟著淡入淡出一起變（自適應在動畫停下後才重算一次）。
                visible: rootWin.isCinema && rootWin.ctb.visible && rootWin.cinFade > 0.01
                opacity: rootWin.cinFade
                Layout.fillWidth: true
                implicitHeight: cinemaFlow.implicitHeight + 8
                Layout.preferredHeight: Math.round(implicitHeight * rootWin.cinFade)
                clip: true
                radius: 9
                color: rootWin.withAlpha(rootWin.cBgHeader, Math.max(0.76, bridge.overlayOpacity))
                border.color: rootWin.withAlpha(rootWin.cBorder, 0.85)
                border.width: 1

                MouseArea {
                    anchors.fill: parent
                    z: 0
                    acceptedButtons: Qt.LeftButton
                    enabled: !bridge.isClickThrough
                    cursorShape: Qt.SizeAllCursor
                    onPressed: if (!rootWin.isMax) rootWin.startSystemMove()
                }

                Flow {
                    id: cinemaFlow
                    anchors {
                        left: parent.left
                        right: parent.right
                        top: parent.top
                        margins: 4
                    }
                    z: 2
                    spacing: 4
                    property var defaultKeys: []
                    property string appliedOrder: ""
                    Component.onCompleted: rootWin.initTbOrder(cinemaFlow, cinemaGrip, bridge.cinemaToolbarOrder)


                    Text {
                        id: cinemaGrip
                        text: "⋮⋮"
                        color: rootWin.cTextSecondary
                        font.pixelSize: 12
                        font.bold: true
                        height: rootWin.cinH
                        verticalAlignment: Text.AlignVCenter
                    }

                    // v3.39 🔒 工具列排列鎖：鎖著＝平常使用；按一下解鎖，每個框框都能拖曳換位置、
                    // 滑到框框右上角按 × 拿掉（同時取消設定裡的勾選）；再按一下鎖定並記住順序。
                    StitchPillBtn {
                        property string tbKey: "lock"
                        objectName: "cinemaTbLock"
                        visible: rootWin.ctb.lock === true || rootWin.toolbarUnlocked
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        activeState: rootWin.toolbarUnlocked
                        labelText: rootWin.toolbarUnlocked ? rootWin.tx("🔓 排列中") : "🔒"
                        tipText: rootWin.toolbarUnlocked ? rootWin.tx("拖曳框框換位置；滑到框框右上角按 × 可以拿掉。按這裡鎖定並記住")
                                                         : rootWin.tx("工具列已鎖定。按一下解鎖，就能拖曳排列、拿掉不用的框框")
                        implicitWidth: Math.ceil(rootWin.toolbarUnlocked ? tmCinLockOn.width : tmCinLockOff.width) + 18
                        onClicked: rootWin.toolbarUnlocked = !rootWin.toolbarUnlocked
                        TextMetrics { id: tmCinLockOn; font.family: "Microsoft JhengHei UI"; font.pixelSize: rootWin.cinFontPx; font.bold: true; text: rootWin.tx("🔓 排列中") }
                        TextMetrics { id: tmCinLockOff; font.family: "Microsoft JhengHei UI"; font.pixelSize: rootWin.cinFontPx; text: "🔒" }
                    }


                    StitchPillBtn {
                        property string tbKey: "expand"
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        activeState: true
                        labelText: rootWin.tx("⛶ 展開")
                        tipText: rootWin.tx("展開還原完整控制介面（保留各自視窗尺寸與位置）")
                        implicitWidth: Math.ceil(cinExpTm.width) + 14
                        onClicked: bridge.toggleSubtitleMode()
                        TextMetrics { id: cinExpTm; font.family: "Microsoft JhengHei UI"; font.pixelSize: rootWin.cinFontPx; font.bold: true; text: rootWin.tx("⛶ 展開") }
                    }

                    Row {
                        property string tbKey: "start"
                        objectName: "cinemaTbStart"
                        spacing: 4
                        visible: true

                        Button {
                            id: btnCinToggle
                            implicitHeight: rootWin.cinH
                            implicitWidth: bridge.isReady ? 30 : 62
                            enabled: !bridge.isClickThrough && !bridge.isBusy && (bridge.isRunning || bridge.isReady)
                            ToolTip.visible: hovered
                            ToolTip.delay: 350
                            ToolTip.text: bridge.isRunning ? rootWin.tx("暫停翻譯") : (bridge.isReady ? rootWin.tx("開始翻譯") : bridge.prepareStepText)
                            onClicked: bridge.toggleRunning()
                            background: Rectangle {
                                radius: 7
                                color: bridge.isRunning ? rootWin.cDangerBg : (bridge.isReady ? rootWin.cAccentDeep : rootWin.cBgPill)
                                border.color: bridge.isRunning ? rootWin.cDanger : (bridge.isReady ? rootWin.cAccent : "#D97706")
                                border.width: 1
                            }
                            contentItem: Text {
                                text: bridge.isRunning ? "⏸" : (bridge.isBusy ? "⏳" : (bridge.isReady ? "▶" : ("⏳" + Math.round(bridge.prepareProgress * 100) + "%")))
                                color: bridge.isRunning ? rootWin.cDangerText : (bridge.isReady ? rootWin.cAccentText : "#FBBF24")
                                font.family: "Microsoft JhengHei UI"
                                font.pixelSize: rootWin.cinFontPx
                                font.bold: true
                                horizontalAlignment: Text.AlignHCenter
                                verticalAlignment: Text.AlignVCenter
                            }
                        }


                        StitchPillBtn {
                            visible: bridge.isRunning || bridge.isBusy
                            implicitHeight: rootWin.cinH
                            fontPx: rootWin.cinFontPx
                            hasCustomBorder: true
                            customBorder: rootWin.cDanger
                            labelText: "⛔"
                            tipText: rootWin.withKey("強制中斷目前辨識與翻譯", "abort")
                            implicitWidth: 28
                            onClicked: bridge.abortNow()
                        }
                    }


                    // 電影字幕顯示句數快速切換 (1~3 句，預設 2 句，自動記憶)
                    Rectangle {
                        property string tbKey: "lines"
                        visible: rootWin.ctb.lines
                        height: rootWin.cinH
                        implicitWidth: lineSelRow.implicitWidth + 10
                        radius: 7
                        color: rootWin.cBgPill
                        border.color: rootWin.cBorder
                        border.width: 1
                        enabled: !bridge.isClickThrough
                        opacity: bridge.isClickThrough ? 0.45 : 1.0

                        Row {
                            id: lineSelRow
                            anchors.centerIn: parent
                            spacing: 3
                            Text {
                                text: rootWin.tx("句數")
                                color: rootWin.cTextSecondary
                                font.family: "Microsoft JhengHei UI"
                                font.pixelSize: rootWin.cinFontPx
                                anchors.verticalCenter: parent.verticalCenter
                            }
                            Repeater {
                                model: [1, 2, 3]
                                Button {
                                    required property int modelData
                                    height: rootWin.cinH - 4
                                    implicitWidth: 20
                                    anchors.verticalCenter: parent.verticalCenter
                                    ToolTip.visible: hovered
                                    ToolTip.delay: 350
                                    ToolTip.text: rootWin.tx("在電影模式保留顯示最新 ") + modelData + rootWin.tx(" 句（將自動記憶）")
                                    onClicked: bridge.setQuickMaxVisibleLines(modelData)
                                    background: Rectangle {
                                        radius: 5
                                        color: bridge.maxVisibleLines === modelData ? rootWin.cAccentDeep : "transparent"
                                    }
                                    contentItem: Text {
                                        text: String(modelData)
                                        color: bridge.maxVisibleLines === modelData ? rootWin.cAccentText : rootWin.cTextPrimary
                                        font.family: "Microsoft JhengHei UI"
                                        font.pixelSize: rootWin.cinFontPx
                                        font.bold: bridge.maxVisibleLines === modelData
                                        horizontalAlignment: Text.AlignHCenter
                                        verticalAlignment: Text.AlignVCenter
                                    }
                                }
                            }
                        }
                    }


                    // v3.13：原文開關（關閉＝只顯示譯文；倍速看片時要讀的字少一半）
                    StitchPillBtn {
                        property string tbKey: "original"
                        objectName: "cinemaTbOriginal"
                        visible: rootWin.ctb.original === true
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        activeState: bridge.showOriginal
                        labelText: bridge.showOriginal ? rootWin.tx("📖 原文：開") : rootWin.tx("📖 原文：關")
                        tipText: bridge.showOriginal ? rootWin.tx("目前顯示外語原文：點擊改成只顯示譯文") : rootWin.tx("目前只顯示譯文：點擊恢復顯示外語原文")
                        implicitWidth: Math.ceil(cinOrigTm.width) + 14
                        onClicked: bridge.toggleShowOriginal()
                        TextMetrics { id: cinOrigTm; font.family: "Microsoft JhengHei UI"; font.pixelSize: rootWin.cinFontPx; font.bold: true; text: rootWin.wider(rootWin.tx("📖 原文：開"), rootWin.tx("📖 原文：關")) }
                    }


                    // 需求：兩種模式的工具列都可以加「導讀」按鈕（原文顏色導讀開關）
                    StitchPillBtn {
                        property string tbKey: "guide"
                        objectName: "cinemaTbGuide"
                        visible: rootWin.ctb.guide === true
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        activeState: bridge.sourceReadingGuide
                        labelText: bridge.sourceReadingGuide ? rootWin.tx("🔦 導讀：開") : rootWin.tx("🔦 導讀：關")
                        tipText: bridge.sourceReadingGuide ? rootWin.tx("目前原文會跟著講者講到哪亮到哪：點擊關閉導讀")
                                                           : rootWin.tx("點擊開啟原文顏色導讀：原文跟著講者講到哪亮到哪（要開著原文才看得到）")
                        implicitWidth: Math.ceil(cinGuideTm.width) + 14
                        onClicked: bridge.toggleReadingGuide()
                        TextMetrics { id: cinGuideTm; font.family: "Microsoft JhengHei UI"; font.pixelSize: rootWin.cinFontPx; font.bold: true; text: rootWin.wider(rootWin.tx("🔦 導讀：開"), rootWin.tx("🔦 導讀：關")) }
                    }


                    // v3.23：沒有下一句時字幕自動消失（秒數在設定調整）
                    StitchPillBtn {
                        property string tbKey: "auto_clear"
                        objectName: "cinemaTbAutoClear"
                        visible: rootWin.ctb.auto_clear === true
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        activeState: bridge.autoClearOn
                        labelText: bridge.autoClearLabel
                        tipText: bridge.autoClearOn ? rootWin.tx("目前沒有下一句時字幕會自動消失：點擊關閉（秒數在設定調整）")
                                                    : rootWin.tx("點擊開啟：沒有下一句時字幕自動消失（秒數在設定調整）")
                        implicitWidth: Math.ceil(cinAutoClearTm.width) + 14
                        onClicked: bridge.toggleAutoClear()
                        TextMetrics { id: cinAutoClearTm; font.family: "Microsoft JhengHei UI"; font.pixelSize: rootWin.cinFontPx; font.bold: true; text: bridge.autoClearLabel }
                    }


                    // 電影字幕透視度 Bar (1%，出廠預設 5%，自動記憶)
                    OpacityControl {
                        property string tbKey: "opacity"
                        visible: rootWin.ctb.opacity
                        barHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        sliderW: 64
                    }


                    StitchPillBtn {
                        property string tbKey: "autofit"
                        visible: rootWin.ctb.autofit
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        activeState: bridge.fontAutoFit
                        labelText: rootWin.tx("🔠 自適")
                        tipText: rootWin.tx("電影模式字體自適應開關（預設開啟並自動記憶）")
                        implicitWidth: Math.ceil(cinAfTm.width) + 14
                        onClicked: bridge.toggleFontAutoFit()
                        TextMetrics { id: cinAfTm; font.family: "Microsoft JhengHei UI"; font.pixelSize: rootWin.cinFontPx; text: rootWin.tx("🔠 自適") }
                    }


                    // 停頓靈敏度：多久沒聲音就視為一句結束並送翻譯（vad_silence_ms，全域辨識設定）
                    CinStepper {
                        property string tbKey: "pause"
                        visible: rootWin.ctb.pause
                        label: rootWin.tx("停頓")
                        valueText: (bridge.vadSilenceMs / 1000).toFixed(2) + "s"
                        tipText: rootWin.tx("停頓靈敏度：說話停頓超過 ") + (bridge.vadSilenceMs / 1000).toFixed(2) + rootWin.tx(" 秒即斷句並翻譯。\n數值越小越靈敏（更快出字幕，但長句較易被切斷）；滾輪或 −/+ 每次 0.05 秒。")
                        onStepDown: bridge.setVadSilenceMs(bridge.vadSilenceMs - 50)
                        onStepUp: bridge.setVadSilenceMs(bridge.vadSilenceMs + 50)
                    }


                    // 原文更新週期：說話途中多久刷新一次即時原文（interim_interval_s）
                    CinStepper {
                        property string tbKey: "interim"
                        visible: rootWin.ctb.interim
                        label: rootWin.tx("原文")
                        valueText: bridge.interimIntervalS.toFixed(2) + "s"
                        tipText: rootWin.tx("原文更新週期：說話途中每 ") + bridge.interimIntervalS.toFixed(2) + rootWin.tx(" 秒刷新一次即時原文。\n數值越小越即時，但 CPU／GPU 負擔越高（入門電腦建議 1.2 秒以上）。")
                        onStepDown: bridge.setInterimInterval(bridge.interimIntervalS - 0.15)
                        onStepUp: bridge.setInterimInterval(bridge.interimIntervalS + 0.15)
                    }


                    // 字級：直接輸入或 −/+；手動設定字級時會自動關閉自適應字體
                    CinStepper {
                        property string tbKey: "font_size"
                        visible: rootWin.ctb.font_size
                        label: rootWin.tx("字級")
                        editable: true
                        inputMin: 12
                        inputMax: 64
                        valueText: String(bridge.fontAutoFit ? rootWin.activeFontZh : bridge.subtitleFontPx)
                        tipText: rootWin.tx("電影字幕中文字級（12～64 px，可直接輸入）。\n手動指定後會自動關閉「🔠 自適」；原文字級自動依比例縮放。")
                        onStepDown: bridge.setSubtitleFontPx((bridge.fontAutoFit ? rootWin.activeFontZh : bridge.subtitleFontPx) - 1)
                        onStepUp: bridge.setSubtitleFontPx((bridge.fontAutoFit ? rootWin.activeFontZh : bridge.subtitleFontPx) + 1)
                        onValueEntered: function(val) { bridge.setSubtitleFontPx(val) }
                    }


                    // 字幕字型
                    StitchCombo {
                        property string tbKey: "font_family"
                        visible: rootWin.ctb.font_family
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        implicitWidth: 132
                        currentVal: bridge.subtitleFontFamily
                        popupMinWidth: 260
                        previewFont: true
                        objectName: "cinFontCombo"
                        tipText: rootWin.tx("字幕字型（原文與譯文；一般與電影模式共用）")
                        itemsModel: bridge.fontFamilyItems
                        onValueChosen: function(val) { bridge.setSubtitleFontFamily(val) }
                    }


                    StitchPillBtn {
                        property string tbKey: "speaker_toggle"
                        visible: rootWin.ctb.speaker_toggle
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        activeState: bridge.showSpeakerName
                        labelText: bridge.showSpeakerName ? rootWin.tx("👤 名稱：開") : rootWin.tx("👤 名稱：關")
                        tipText: rootWin.tx("切換是否在電影字幕中顯示講者／使用者名稱（預設關閉並自動記憶）")
                        implicitWidth: Math.ceil(cinSpkNameTm.width) + 14
                        onClicked: bridge.toggleShowSpeakerName()
                        TextMetrics { id: cinSpkNameTm; font.family: "Microsoft JhengHei UI"; font.pixelSize: rootWin.cinFontPx; font.bold: true; text: rootWin.wider(rootWin.tx("👤 名稱：開"), rootWin.tx("👤 名稱：關")) }
                    }


                    StitchPillBtn {
                        property string tbKey: "topmost"
                        visible: rootWin.ctb.topmost
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        activeState: bridge.alwaysOnTop
                        labelText: bridge.alwaysOnTop ? rootWin.tx("📌 置頂中") : rootWin.tx("📌 置頂")
                        tipText: bridge.alwaysOnTop ? rootWin.tx("取消最上層鎖定") : rootWin.tx("鎖定視窗於最上層（浮在影片／會議上方）")
                        implicitWidth: Math.ceil(cinPinTm.width) + 14
                        onClicked: bridge.toggleAlwaysOnTop()
                        TextMetrics { id: cinPinTm; font.family: "Microsoft JhengHei UI"; font.pixelSize: rootWin.cinFontPx; text: rootWin.wider(rootWin.tx("📌 置頂中"), rootWin.tx("📌 置頂")) }
                    }


                    StitchPillBtn {
                        property string tbKey: "clickthrough"
                        visible: rootWin.ctb.clickthrough
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        activeState: bridge.isClickThrough
                        enabled: true
                        labelText: bridge.isClickThrough ? rootWin.tx("🔒 解鎖") : rootWin.tx("🔓 穿透")
                        tipText: rootWin.withKey("切換滑鼠穿透", "clickthrough")
                        implicitWidth: Math.ceil(cinLockTm.width) + 14
                        onClicked: bridge.toggleClickThrough()
                        TextMetrics { id: cinLockTm; font.family: "Microsoft JhengHei UI"; font.pixelSize: rootWin.cinFontPx; text: rootWin.wider(rootWin.tx("🔓 穿透"), rootWin.tx("🔒 解鎖")) }
                    }


                    StitchCombo {
                        property string tbKey: "skin_picker"
                        visible: rootWin.ctb.skin_picker
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        implicitWidth: Math.ceil(tmSkin.width) + 32
                        currentVal: bridge.themeSkin
                        showColorDot: true
                        tipText: rootWin.tx("切換 Stitch 設計皮膚")
                        itemsModel: rootWin.mSkins
                        onValueChosen: function(val) { bridge.setQuickThemeSkin(val) }
                    }


                    // 自由選用的進階電影工具列選項（設定頁面可自由勾選）
                    Rectangle {
                        property string tbKey: "status"
                        visible: rootWin.ctb.status || rootWin.ctb.level || rootWin.ctb.lang_badge
                        height: rootWin.cinH
                        implicitWidth: Math.min(260, cinStatRow.implicitWidth + 14)
                        radius: 7
                        color: rootWin.cBgPill
                        border.color: rootWin.cBorderSubtle
                        border.width: 1
                        RowLayout {
                            id: cinStatRow
                            anchors.centerIn: parent
                            spacing: 6
                            Rectangle {
                                visible: rootWin.ctb.status
                                width: 7; height: 7; radius: 4
                                color: bridge.isRunning ? rootWin.cAccent : (bridge.isReady ? rootWin.cSecondary : "#F59E0B")
                            }
                            Text {
                                visible: rootWin.ctb.status
                                Layout.maximumWidth: 140
                                text: bridge.statusText
                                color: rootWin.cTextPrimary
                                font.family: "Microsoft JhengHei UI"
                                font.pixelSize: rootWin.cinFontPx
                                elide: Text.ElideRight
                            }
                            Row {
                                visible: rootWin.ctb.level
                                spacing: 2
                                Repeater {
                                    model: [0.45, 0.80, 1.0, 0.72, 0.42]
                                    Rectangle {
                                        readonly property real lvl: Math.max(0.0, Math.min(1.0, bridge.audioLevel))
                                        width: 2.5
                                        height: Math.max(4, Math.round(4 + lvl * 12 * modelData))
                                        radius: 1.5
                                        anchors.verticalCenter: parent.verticalCenter
                                        color: lvl > 0.65 ? rootWin.cAccent : rootWin.cSecondary
                                    }
                                }
                            }
                            Text {
                                visible: rootWin.ctb.lang_badge
                                text: bridge.detectedLangLabel
                                color: rootWin.cSecondary
                                font.family: "Microsoft JhengHei UI"
                                font.pixelSize: rootWin.cinFontPx
                                font.bold: true
                            }
                        }
                    }


                    StitchCombo {
                        property string tbKey: "audio_source"
                        visible: rootWin.ctb.audio_source
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        implicitWidth: Math.ceil(tmSource.width) + 36
                        currentVal: bridge.audioMode
                        tipText: rootWin.tx("切換音訊來源")
                        itemsModel: rootWin.mSources
                        onValueChosen: function(val) { bridge.setQuickAudioMode(val) }
                    }


                    CrosshairButton {
                        property string tbKey: "window_picker"
                        visible: rootWin.ctb.window_picker
                        btnSize: rootWin.cinH
                    }

                    Row {
                        property string tbKey: "langs"
                        objectName: "cinemaTbLangs"
                        spacing: 4
                        visible: rootWin.ctb.langs || rootWin.ctb.swap === true

                        StitchCombo {
                            visible: rootWin.ctb.langs
                            implicitHeight: rootWin.cinH
                            fontPx: rootWin.cinFontPx
                            implicitWidth: Math.max(Math.ceil(tmSrcLang.width) + 38, 88)
                            currentVal: bridge.sourceLanguage
                            itemsModel: rootWin.mSrcLangs
                            onValueChosen: function(val) { bridge.setQuickSourceLang(val) }
                        }


                        StitchPillBtn {
                            visible: rootWin.ctb.langs || rootWin.ctb.swap === true
                            implicitHeight: rootWin.cinH
                            fontPx: rootWin.cinFontPx
                            labelText: "⇄"
                            tipText: rootWin.tx("互換來源與目標語言（例如 英文 → 繁中 變成 中文 → 英文）")
                            implicitWidth: 26
                            onClicked: bridge.swapLanguages()
                        }


                        StitchCombo {
                            visible: rootWin.ctb.langs
                            implicitHeight: rootWin.cinH
                            fontPx: rootWin.cinFontPx
                            implicitWidth: Math.ceil(tmDstLang.width) + 34
                            currentVal: bridge.targetLanguage
                            itemsModel: rootWin.mDstLangs
                            onValueChosen: function(val) { bridge.setQuickTargetLang(val) }
                        }
                    }


                    StitchCombo {
                        property string tbKey: "trans_engine"
                        visible: rootWin.ctb.trans_engine
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        implicitWidth: Math.ceil(tmEngine.width) + 34
                        currentVal: bridge.translatorProvider
                        accentBorder: bridge.translatorProvider === "offline_nmt"
                        itemsModel: rootWin.mEngines
                        onValueChosen: function(val) { bridge.setQuickTranslatorProvider(val) }
                    }


                    StitchCombo {
                        property string tbKey: "online_service"
                        visible: rootWin.ctb.online_service
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        implicitWidth: Math.ceil(tmOnline.width) + 34
                        currentVal: bridge.onlineService
                        itemsModel: rootWin.mOnline
                        onValueChosen: function(val) { bridge.setQuickOnlineService(val) }
                    }


                    StitchPillBtn {
                        property string tbKey: "offline_packs"
                        visible: rootWin.ctb.offline_packs
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        labelText: bridge.offlinePackBadgeText
                        implicitWidth: Math.max(80, Math.ceil(cinPkTm.width) + 14)
                        onClicked: bridge.openOfflinePacks()
                        TextMetrics { id: cinPkTm; font.family: "Microsoft JhengHei UI"; font.pixelSize: rootWin.cinFontPx; text: bridge.offlinePackBadgeText }
                    }


                    StitchPillBtn {
                        property string tbKey: "speakers"
                        visible: rootWin.ctb.speakers
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        labelText: bridge.speakerCountText
                        implicitWidth: Math.max(66, Math.ceil(cinSpkTm.width) + 14)
                        onClicked: bridge.openSpeakerManager()
                        TextMetrics { id: cinSpkTm; font.family: "Microsoft JhengHei UI"; font.pixelSize: rootWin.cinFontPx; text: bridge.speakerCountText }
                    }


                    StitchPillBtn {
                        property string tbKey: "history"
                        visible: rootWin.ctb.history
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        labelText: rootWin.tx("📜 紀錄")
                        implicitWidth: Math.max(62, Math.ceil(cinHistTm.width) + 16)  // v3.40：其他語言的字比較長
                        TextMetrics { id: cinHistTm; font.family: "Microsoft JhengHei UI"; font.pixelSize: rootWin.cinFontPx; text: rootWin.tx("📜 紀錄") }
                        onClicked: bridge.toggleDrawer()
                    }


                    StitchPillBtn {
                        property string tbKey: "hide_toolbar"
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        labelText: "👁"
                        tipText: rootWin.tx("收起整條電影工具列（不是隱藏原文；要只看譯文請按「📖 原文」）。滑鼠移入視窗右上角或從系統匣可隨時恢復")
                        implicitWidth: 26
                        onClicked: bridge.toggleSubtitleToolbarVisible()
                    }


                    StitchPillBtn {
                        property string tbKey: "ui_lang"
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        labelText: bridge.uiLangShort
                        tipText: rootWin.tx("介面語言（點一下選擇）") + "：" + bridge.uiLangName
                        implicitWidth: 30
                        onClicked: bridge.showUiLanguageMenu()
                    }


                    StitchPillBtn {
                        property string tbKey: "settings"
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        labelText: "⚙"
                        tipText: rootWin.tx("開啟設定選單（自訂電影模式工具列顯示項目與皮膚）")
                        implicitWidth: 26
                        onClicked: bridge.openSettings()
                    }


                    // v3.37 工具列最右邊（跟一般模式一樣，鐵則 U36）：給對方看的 📋 📺，最右邊 📚 線上查字典
                    StitchPillBtn {
                        property string tbKey: "peer_copy"
                        objectName: "cinemaTbPeerCopy"
                        visible: rootWin.ctb.peer_copy === true
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        labelText: "📋"
                        tipText: rootWin.withKey("複製最新一句的譯文（到聊天視窗貼上給對方）", "copy_last")
                        implicitWidth: 30
                        onClicked: bridge.copyLatestForPeer()
                    }

                    StitchPillBtn {
                        property string tbKey: "peer_window"
                        objectName: "cinemaTbPeerWin"
                        visible: rootWin.ctb.peer_window === true
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        activeState: bridge.peerWindowOpen
                        labelText: "📺"
                        tipText: rootWin.withKey(bridge.peerWindowOpen ? "關閉字幕分享視窗" : "字幕分享視窗：只有譯文，在 Teams 分享這個視窗給對方看", "peer_window")
                        implicitWidth: 30
                        onClicked: bridge.togglePeerWindow()
                    }

                    // v3.44 會議小幫手（兩種模式都有，鐵則 U36）
                    StitchPillBtn {
                        property string tbKey: "recap"
                        objectName: "cinemaTbRecap"
                        visible: rootWin.ctb.recap === true
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        labelText: "🗒"
                        tipText: rootWin.withKey("剛剛講了什麼：最近 5 分鐘的重點", "recap")
                        implicitWidth: 30
                        onClicked: bridge.openRecap()
                    }

                    StitchPillBtn {
                        property string tbKey: "quick_reply"
                        objectName: "cinemaTbQuickReply"
                        visible: rootWin.ctb.quick_reply === true
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        labelText: "💬"
                        tipText: rootWin.withKey("快速回話：打中文，翻成對方的語言（可複製或念給對方）", "quick_reply")
                        implicitWidth: 30
                        onClicked: bridge.openQuickReply()
                    }

                    StitchPillBtn {
                        property string tbKey: "region"
                        objectName: "cinemaTbRegion"
                        visible: rootWin.ctb.region === true
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        labelText: "🔍"
                        tipText: rootWin.withKey("框選翻譯：框住螢幕任一塊（簡報、聊天、網頁），讀出文字再翻譯", "region_translate")
                        implicitWidth: 30
                        onClicked: bridge.startRegionTranslate()
                    }

                    StitchPillBtn {
                        property string tbKey: "dictionary"
                        objectName: "cinemaTbDict"
                        visible: rootWin.ctb.dictionary === true
                        implicitHeight: rootWin.cinH
                        fontPx: rootWin.cinFontPx
                        labelText: "📚"
                        tipText: rootWin.dictTip()
                        implicitWidth: 30
                        onClicked: bridge.lookupDictionary(rootWin.lookupText)
                    }
                }

                TbArranger {
                    objectName: "cinemaTbArranger"
                    anchors.fill: cinemaFlow
                    flow: cinemaFlow
                    fixedFirst: cinemaGrip
                    cinema: true
                }
            }

            // ================================================================
            // Row 1: Studio Brand Identity + Live Equalizer Telemetry + Right Cluster
            // ================================================================
            Rectangle {
                id: headerCard
                objectName: "headerCard"
                visible: !rootWin.isCinema
                Layout.fillWidth: true
                implicitHeight: headerRow.implicitHeight + 10
                radius: 10
                color: rootWin.withAlpha(rootWin.cBgHeader, Math.min(0.98, Math.max(0.28, bridge.overlayOpacity)))
                border.color: rootWin.withAlpha(rootWin.cBorderSubtle, Math.max(0.25, bridge.overlayOpacity * 0.85))
                border.width: 1

                RowLayout {
                    id: headerRow
                    anchors.fill: parent
                    anchors.leftMargin: 10
                    anchors.rightMargin: 8
                    anchors.topMargin: 5
                    anchors.bottomMargin: 5
                    spacing: 8

                    // 1A: App Identity + v3.1.0 STUDIO Pill
                    RowLayout {
                        id: hdrBrand
                        spacing: 6
                        visible: headerRow.width > hdrBrand.implicitWidth + hdrRight.implicitWidth + 260
                        Rectangle {
                            width: 24
                            height: 24
                            radius: 6
                            color: rootWin.withAlpha(rootWin.cAccentDeep, 0.22)
                            border.color: rootWin.withAlpha(rootWin.cAccent, 0.55)
                            border.width: 1
                            Row {
                                anchors.centerIn: parent
                                spacing: 2
                                Repeater {
                                    model: [7, 13, 9]
                                    Rectangle {
                                        width: 2.5
                                        height: modelData
                                        radius: 1.5
                                        anchors.verticalCenter: parent.verticalCenter
                                        color: rootWin.cAccent
                                    }
                                }
                            }
                        }
                        Text {
                            text: "EvoInterpreter"
                            color: rootWin.cTextPrimary
                            font.family: "Microsoft JhengHei UI"
                            font.pixelSize: Math.max(12, bridge.effFontToolbar)
                            font.bold: true
                        }
                        Rectangle {
                            radius: 5
                            color: rootWin.withAlpha(rootWin.cAccentDeep, 0.18)
                            border.color: rootWin.withAlpha(rootWin.cAccent, 0.45)
                            border.width: 1
                            implicitWidth: verTagTxt.implicitWidth + 10
                            implicitHeight: verTagTxt.implicitHeight + 4
                            Text {
                                id: verTagTxt
                                anchors.centerIn: parent
                                text: "v" + bridge.appVersion + " STUDIO"
                                color: rootWin.cAccent
                                font.family: "Consolas"
                                font.pixelSize: Math.max(10, bridge.effFontStatus)
                                font.bold: true
                            }
                        }
                    }

                    // 1B: 狀態徽章 + 7-Bar 聲波等化器 + 語言路徑膠囊
                    Rectangle {
                        id: telemetryPill
                        visible: bridge.tbShowStatus || bridge.tbShowLevel || bridge.tbShowLangBadge
                        Layout.fillWidth: true
                        Layout.minimumWidth: 40
                        Layout.preferredWidth: 96
                        clip: true
                        implicitHeight: rootWin.ctrlH
                        radius: 8
                        color: rootWin.withAlpha(rootWin.cBgPill, 0.72)
                        border.color: rootWin.withAlpha(rootWin.cBorderSubtle, 0.75)
                        border.width: 1

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 10
                            anchors.rightMargin: 8
                            spacing: 8

                            Rectangle {
                                visible: bridge.tbShowStatus
                                width: 8
                                height: 8
                                radius: 4
                                color: bridge.isRunning ? rootWin.cAccent : (bridge.isReady ? rootWin.cSecondary : "#F59E0B")
                            }

                            Text {
                                visible: bridge.tbShowStatus
                                Layout.fillWidth: true
                                Layout.minimumWidth: 24
                                clip: true
                                text: bridge.statusText
                                color: bridge.isReady || bridge.isRunning ? rootWin.cTextPrimary : "#F59E0B"
                                font.family: "Microsoft JhengHei UI"
                                font.pixelSize: bridge.effFontToolbar
                                font.bold: true
                                elide: Text.ElideRight
                            }

                            // 7-Bar Studio Equalizer Meter
                            // v3.9.0：膠囊變窄時依序收起語言徽章、音量條，狀態文字至少保留約 5 個字
                            Row {
                                visible: bridge.tbShowLevel && telemetryPill.width >= 62 + (bridge.tbShowStatus ? 96 : 0)
                                spacing: 2.5
                                Layout.alignment: Qt.AlignVCenter
                                Repeater {
                                    model: [0.42, 0.72, 0.96, 1.0, 0.88, 0.64, 0.38]
                                    Rectangle {
                                        readonly property real lvl: Math.max(0.0, Math.min(1.0, bridge.audioLevel))
                                        width: 3
                                        height: Math.max(4, Math.round(4 + lvl * 14 * modelData))
                                        radius: 1.5
                                        anchors.verticalCenter: parent.verticalCenter
                                        color: lvl > 0.65 ? rootWin.cAccent : (lvl > 0.15 ? rootWin.cSecondary : rootWin.withAlpha(rootWin.cTextSecondary, 0.35))
                                        Behavior on height { NumberAnimation { duration: 70 } }
                                    }
                                }
                            }

                            Rectangle {
                                visible: bridge.tbShowLangBadge && telemetryPill.width >= implicitWidth + 26 + (bridge.tbShowLevel ? 44 : 0) + (bridge.tbShowStatus ? 96 : 0)
                                radius: 5
                                color: rootWin.withAlpha(rootWin.cSecondary, 0.18)
                                border.color: rootWin.withAlpha(rootWin.cSecondary, 0.45)
                                border.width: 1
                                implicitWidth: langRouteTxt.implicitWidth + 12
                                implicitHeight: Math.max(20, langRouteTxt.implicitHeight + 4)
                                Text {
                                    id: langRouteTxt
                                    anchors.centerIn: parent
                                    text: bridge.detectedLangLabel
                                    color: rootWin.cSecondary
                                    font.family: "Microsoft JhengHei UI"
                                    font.pixelSize: Math.max(10, bridge.effFontToolbar - 1)
                                    font.bold: true
                                }
                            }
                        }
                    }

                    // 1C: 右側快速模式、最上層、穿透、齒輪、縮小/放大/關閉
                    RowLayout {
                        id: hdrRight
                        spacing: 4

                        StitchPillBtn {
                            id: btnCinemaMode
                            visible: bridge.tbShowSubtitleMode
                            labelText: rootWin.tx("🎬 電影模式")
                            tipText: rootWin.tx("切換成「電影模式」：隱藏上方工具列，可縮小至最小 340×64 並拖曳至任何螢幕影片或聊天畫面上")
                            implicitWidth: Math.ceil(tmCinema.width) + 18
                            onClicked: bridge.toggleSubtitleMode()
                        }

                        StitchPillBtn {
                            id: btnTopMost
                            visible: bridge.tbShowTopmost
                            activeState: bridge.alwaysOnTop
                            labelText: bridge.alwaysOnTop ? rootWin.tx("📌 置頂中") : rootWin.tx("📌 置頂")
                            tipText: bridge.alwaysOnTop
                                     ? rootWin.tx("目前已鎖定在最上層：點擊關閉鎖定，即可恢復一般層級並參與 Windows 螢幕排列")
                                     : rootWin.tx("目前已關閉最上層鎖定：點擊可鎖定主視窗永遠浮在所有視窗最上方")
                            implicitWidth: Math.ceil(tmTopMost.width) + 16
                            onClicked: bridge.toggleAlwaysOnTop()
                        }

                        StitchPillBtn {
                            id: btnLock
                            visible: bridge.tbShowClickthrough
                            activeState: bridge.isClickThrough
                            enabled: true
                            labelText: bridge.isClickThrough ? rootWin.tx("🔒 解鎖") : rootWin.tx("🔓 穿透")
                            tipText: rootWin.withKey("開啟後滑鼠可直接穿透點擊底部視窗", "clickthrough")
                            implicitWidth: Math.ceil(tmLock.width) + 16
                            onClicked: bridge.toggleClickThrough()
                        }

                        StitchPillBtn {
                            id: btnUiLang
                            labelText: bridge.uiLangShort
                            tipText: rootWin.tx("介面語言（點一下選擇）") + "：" + bridge.uiLangName
                            implicitWidth: rootWin.winBtnW
                            onClicked: bridge.showUiLanguageMenu()
                        }

                        StitchPillBtn {
                            id: btnCfg
                            labelText: "⚙"
                            tipText: rootWin.tx("開啟完整設定選單（模型 / 語言 / 皮膚主題 / 電影模式 / 字體）")
                            implicitWidth: rootWin.winBtnW
                            onClicked: bridge.openSettings()
                        }

                        // 設定齒輪與 縮小/放大/關閉 保留明確視覺間距
                        Item {
                            implicitWidth: 8
                            implicitHeight: rootWin.ctrlH
                        }

                        StitchPillBtn {
                            labelText: "—"
                            tipText: rootWin.tx("縮小視窗至工作列")
                            implicitWidth: rootWin.winBtnW
                            onClicked: bridge.minimizeWindow()
                        }

                        StitchPillBtn {
                            labelText: rootWin.isMax ? "❐" : "□"
                            tipText: rootWin.isMax ? rootWin.tx("還原視窗大小") : rootWin.tx("最大化視窗")
                            implicitWidth: rootWin.winBtnW
                            onClicked: bridge.toggleMaximize()
                        }

                        Button {
                            id: btnClose
                            implicitHeight: rootWin.ctrlH
                            implicitWidth: rootWin.winBtnW
                            enabled: !bridge.isClickThrough
                            ToolTip.visible: hovered
                            ToolTip.delay: 420
                            ToolTip.text: rootWin.tx("關閉或縮到右下角系統匣")
                            onClicked: bridge.requestClose()
                            background: Rectangle {
                                radius: 7
                                color: btnClose.hovered ? rootWin.cDangerBg : rootWin.cBgPill
                                border.color: btnClose.hovered ? rootWin.cDanger : rootWin.cBorder
                                border.width: 1
                            }
                            contentItem: Text {
                                text: "✕"
                                color: btnClose.hovered ? rootWin.cDangerText : rootWin.cTextPrimary
                                font.family: "Microsoft JhengHei UI"
                                font.pixelSize: bridge.effFontToolbar
                                font.bold: true
                                horizontalAlignment: Text.AlignHCenter
                                verticalAlignment: Text.AlignVCenter
                            }
                        }
                    }
                }
            }

            // ================================================================
            // Row 2: Stitch Grouped Control Clusters (來源・語言與翻譯引擎・皮膚與輔助)
            // ================================================================
            // v3.39：工具列是「一排框框，視窗窄了就換行」——以前分成五組、各組有外框；
            // 現在每個框框都是這個 Flow 的直接子項目，順序由使用者排（bridge.normalToolbarOrder，rootWin.applyTbOrder）。
            Item {
                id: controlDeckBox
                objectName: "controlDeckBox"
                visible: !rootWin.isCinema
                Layout.fillWidth: true
                implicitHeight: controlDeck.implicitHeight

                Flow {
                    id: controlDeck
                    objectName: "controlDeck"
                    width: parent.width
                    spacing: 6
                    property var defaultKeys: []
                    property string appliedOrder: ""
                    Component.onCompleted: rootWin.initTbOrder(controlDeck, null, bridge.normalToolbarOrder)

                    // v3.39 🔒 工具列排列鎖：鎖著＝平常使用；按一下解鎖，每個框框都能拖曳換位置、
                    // 滑到框框右上角按 × 拿掉（同時取消設定裡的勾選）；再按一下鎖定並記住順序。
                    StitchPillBtn {
                        property string tbKey: "lock"
                        objectName: "normalTbLock"
                        visible: rootWin.ntb.lock === true || rootWin.toolbarUnlocked
                        activeState: rootWin.toolbarUnlocked
                        labelText: rootWin.toolbarUnlocked ? rootWin.tx("🔓 排列中") : "🔒"
                        tipText: rootWin.toolbarUnlocked ? rootWin.tx("拖曳框框換位置；滑到框框右上角按 × 可以拿掉。按這裡鎖定並記住")
                                                         : rootWin.tx("工具列已鎖定。按一下解鎖，就能拖曳排列、拿掉不用的框框")
                        implicitWidth: Math.ceil(rootWin.toolbarUnlocked ? tmTbLockOn.width : tmTbLockOff.width) + 18
                        onClicked: rootWin.toolbarUnlocked = !rootWin.toolbarUnlocked
                        TextMetrics { id: tmTbLockOn; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; font.bold: true; text: rootWin.tx("🔓 排列中") }
                        TextMetrics { id: tmTbLockOff; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; text: "🔒" }
                    }


                    StitchCombo {
                        property string tbKey: "audio_source"
                        id: cmbSource
                        visible: bridge.tbShowAudioSource
                        implicitWidth: Math.ceil(tmSource.width) + 42
                        currentVal: bridge.audioMode
                        tipText: rootWin.tx("即時切換擷取音源（切換後立即套用，不中斷翻譯）")
                        itemsModel: rootWin.mSources
                        onValueChosen: function(val) { bridge.setQuickAudioMode(val) }
                    }

                    Row {
                        property string tbKey: "window_picker"
                        objectName: "normalTbWindowPicker"
                        spacing: 5
                        visible: bridge.tbShowWindowPicker

                        // Process Explorer 拖曳準心鎖定視窗按鈕
                        CrosshairButton {
                            id: btnWindowPicker
                            visible: bridge.tbShowWindowPicker
                            btnSize: rootWin.ctrlH
                        }


                        Button {
                            id: lockedWindowChip
                            visible: bridge.tbShowWindowPicker && bridge.hasLockedWindow
                            implicitHeight: rootWin.ctrlH
                            implicitWidth: Math.min(200, Math.ceil(lockedChipTxt.implicitWidth) + 18)
                            enabled: !bridge.isClickThrough
                            ToolTip.visible: hovered
                            ToolTip.delay: 350
                            ToolTip.text: rootWin.tx("目前鎖定視窗：") + bridge.lockedWindowLabel + rootWin.tx("\n點擊可解除鎖定並恢復系統音訊")
                            onClicked: bridge.unlockTargetWindow()
                            background: Rectangle {
                                radius: 7
                                color: lockedWindowChip.hovered ? rootWin.cAccentDeep : rootWin.withAlpha(rootWin.cAccentDeep, 0.24)
                                border.color: rootWin.cAccent
                                border.width: 1
                            }
                            contentItem: Text {
                                id: lockedChipTxt
                                text: bridge.lockedWindowLabel + " ✕"
                                color: lockedWindowChip.hovered ? rootWin.cAccentText : rootWin.cAccent
                                font.family: "Microsoft JhengHei UI"
                                font.pixelSize: Math.max(10, bridge.effFontToolbar - 1)
                                font.bold: true
                                elide: Text.ElideMiddle
                                horizontalAlignment: Text.AlignHCenter
                                verticalAlignment: Text.AlignVCenter
                            }
                        }
                    }


                    // v3.21 念給對方聽：念出我最新一句的英文（正在念時按一下停止）
                    Button {
                        property string tbKey: "voice_out"
                        id: voiceOutBtn
                        objectName: "voiceOutBtn"
                        visible: bridge.tbShowAudioSource && bridge.voiceOutAvailable
                        implicitHeight: rootWin.ctrlH
                        implicitWidth: rootWin.ctrlH + 6
                        enabled: !bridge.isClickThrough
                        ToolTip.visible: hovered
                        ToolTip.delay: 350
                        ToolTip.text: rootWin.withKey(bridge.voiceOutBusy ? "停止念" : "念給對方聽：念出我最新一句的英文", "speak_last")
                        onClicked: bridge.speakLatest()
                        background: Rectangle {
                            radius: 7
                            color: bridge.voiceOutBusy ? rootWin.cAccentDeep : (voiceOutBtn.hovered ? rootWin.withAlpha(rootWin.cAccentDeep, 0.5) : "transparent")
                            border.color: rootWin.withAlpha(rootWin.cAccent, 0.7)
                            border.width: 1
                        }
                        contentItem: Text {
                            text: bridge.voiceOutBusy ? "⏹" : "🔊"
                            color: rootWin.cAccent
                            font.pixelSize: Math.max(11, bridge.effFontToolbar)
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                    }

                    Row {
                        property string tbKey: "langs"
                        objectName: "normalTbLangs"
                        spacing: 5
                        visible: bridge.tbShowLangs

                        StitchCombo {
                            id: cmbSrcLang
                            visible: bridge.tbShowLangs
                            implicitWidth: Math.max(Math.ceil(tmSrcLang.width) + 46, 98)
                            currentVal: bridge.sourceLanguage
                            tipText: rootWin.tx("選擇來源語音語言（自動偵測或指定單一語言）")
                            itemsModel: rootWin.mSrcLangs
                            onValueChosen: function(val) { bridge.setQuickSourceLang(val) }
                        }


                        StitchPillBtn {
                            id: btnSwapLang
                            visible: bridge.tbShowLangs
                            labelText: "⇄"
                            tipText: rootWin.tx("互換來源與目標語言（例如 英文 → 繁中 變成 中文 → 英文）")
                            implicitWidth: rootWin.winBtnW
                            onClicked: bridge.swapLanguages()
                        }


                        StitchCombo {
                            id: cmbDstLang
                            visible: bridge.tbShowLangs
                            implicitWidth: Math.ceil(tmDstLang.width) + 38
                            currentVal: bridge.targetLanguage
                            tipText: rootWin.tx("選擇目標字幕顯示語言（可即時切換）")
                            itemsModel: rootWin.mDstLangs
                            onValueChosen: function(val) { bridge.setQuickTargetLang(val) }
                        }
                    }


                    StitchCombo {
                        property string tbKey: "trans_engine"
                        id: cmbTransEngine
                        visible: bridge.tbShowTransEngine
                        implicitWidth: Math.ceil(tmEngine.width) + 38
                        currentVal: bridge.translatorProvider
                        accentBorder: bridge.translatorProvider === "offline_nmt"
                        tipText: rootWin.tx("翻譯過程中亦可隨時無縫切換：智慧自動／離線翻譯包／免費線上／LM Studio／Ollama")
                        itemsModel: rootWin.mEngines
                        onValueChosen: function(val) { bridge.setQuickTranslatorProvider(val) }
                    }


                    StitchCombo {
                        property string tbKey: "online_service"
                        id: cmbOnline
                        visible: bridge.tbShowOnlineService
                        implicitWidth: Math.ceil(tmOnline.width) + 38
                        currentVal: bridge.onlineService
                        tipText: rootWin.tx("快速切換免設定線上翻譯服務")
                        itemsModel: rootWin.mOnline
                        onValueChosen: function(val) { bridge.setQuickOnlineService(val) }
                    }

                    Row {
                        property string tbKey: "start"
                        objectName: "normalTbStart"
                        spacing: 5
                        visible: true

                        Button {
                            id: btnToggle
                            implicitHeight: rootWin.ctrlH
                            implicitWidth: Math.ceil(Math.max(tmStart.width, tmWait.width)) + 24
                            enabled: !bridge.isClickThrough && !bridge.isBusy && (bridge.isRunning || bridge.isReady)
                            ToolTip.visible: hovered
                            ToolTip.delay: 420
                            ToolTip.text: bridge.isReady ? rootWin.tx("開始或暫停即時語音辨識與翻譯") : bridge.prepareStepText
                            onClicked: bridge.toggleRunning()
                            background: Rectangle {
                                radius: 7
                                color: bridge.isRunning
                                       ? rootWin.cDangerBg
                                       : (bridge.isBusy
                                          ? "#6B5020"
                                          : (bridge.isReady
                                             ? (btnToggle.hovered ? rootWin.cAccent : rootWin.cAccentDeep)
                                             : rootWin.cBgPill))
                                border.color: bridge.isRunning
                                              ? rootWin.cDanger
                                              : (bridge.isBusy ? "#F59E0B" : (bridge.isReady ? rootWin.cAccent : "#D97706"))
                                border.width: 1.2
                            }
                            contentItem: Text {
                                text: bridge.isRunning
                                      ? rootWin.tx("⏸ 暫停")
                                      : (bridge.isBusy
                                         ? rootWin.tx("⏳ 切換中…")
                                         : (bridge.isReady
                                            ? rootWin.tx("▶ 開始翻譯")
                                            : (rootWin.tx("⏳ 準備中 ") + Math.round(bridge.prepareProgress * 100) + "%")))
                                color: bridge.isRunning
                                       ? rootWin.cDangerText
                                       : (bridge.isReady ? rootWin.cAccentText : "#FBBF24")
                                font.family: "Microsoft JhengHei UI"
                                font.pixelSize: bridge.effFontToolbar
                                font.bold: true
                                horizontalAlignment: Text.AlignHCenter
                                verticalAlignment: Text.AlignVCenter
                            }
                        }


                        Button {
                            id: btnAbort
                            visible: bridge.isRunning || bridge.isBusy
                            implicitHeight: rootWin.ctrlH
                            implicitWidth: Math.ceil(tmAbort.width) + 18
                            enabled: !bridge.isClickThrough
                            ToolTip.visible: hovered
                            ToolTip.delay: 350
                            ToolTip.text: rootWin.withKey("強制立即中斷目前所有辨識與翻譯", "abort")
                            onClicked: bridge.abortNow()
                            background: Rectangle {
                                radius: 7
                                color: btnAbort.hovered ? rootWin.cDanger : rootWin.cDangerBg
                                border.color: rootWin.cDanger
                                border.width: 1
                            }
                            contentItem: Text {
                                text: rootWin.tx("⛔ 中斷")
                                color: btnAbort.hovered ? "#FFFFFF" : rootWin.cDangerText
                                font.family: "Microsoft JhengHei UI"
                                font.pixelSize: bridge.effFontToolbar
                                font.bold: true
                                horizontalAlignment: Text.AlignHCenter
                                verticalAlignment: Text.AlignVCenter
                            }
                        }
                    }


                    StitchCombo {
                        property string tbKey: "skin_picker"
                        id: cmbSkin
                        visible: bridge.tbShowSkinPicker
                        implicitWidth: Math.ceil(tmSkin.width) + 38
                        currentVal: bridge.themeSkin
                        showColorDot: true
                        tipText: rootWin.tx("即時切換主視窗與所有設定選單的 Stitch 設計皮膚")
                        itemsModel: rootWin.mSkins
                        onValueChosen: function(val) { bridge.setQuickThemeSkin(val) }
                    }


                    // 背景透視度調整條（0%~100%，每 1% 一格）
                    OpacityControl {
                        property string tbKey: "opacity"
                        id: opacityBarWrap
                        visible: bridge.tbShowOpacity
                        barHeight: rootWin.ctrlH
                        fontPx: Math.max(11, bridge.effFontToolbar - 1)
                        sliderW: 72
                    }


                    StitchPillBtn {
                        property string tbKey: "autofit"
                        visible: bridge.tbShowAutofit
                        activeState: bridge.fontAutoFit
                        labelText: rootWin.tx("🔠 自適")
                        tipText: rootWin.tx("自動依視窗大小縮放字幕字體（更新頻率可於設定調整）")
                        implicitWidth: Math.ceil(tmAutoFit.width) + 18
                        onClicked: bridge.toggleFontAutoFit()
                    }


                    StitchPillBtn {
                        property string tbKey: "offline_packs"
                        visible: bridge.tbShowOfflinePacks
                        labelText: bridge.offlinePackBadgeText
                        tipText: rootWin.tx("開啟離線翻譯語言包管理（檢視容量 MB、下載進度或刪除語言包）")
                        hasCustomBorder: bridge.translatorProvider === "offline_nmt"
                        customBorder: rootWin.cAccent
                        implicitWidth: Math.max(Math.ceil(btnOfflineMeasure.width) + 18, 86)
                        onClicked: bridge.openOfflinePacks()
                        TextMetrics { id: btnOfflineMeasure; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; text: bridge.offlinePackBadgeText }
                    }


                    StitchPillBtn {
                        property string tbKey: "speakers"
                        visible: bridge.tbShowSpeakers
                        labelText: bridge.speakerCountText
                        tipText: bridge.speakerSummaryTip
                        implicitWidth: Math.max(Math.ceil(tmSpeakers.width * 0.72), Math.ceil(btnSpkMeasure.width)) + 18
                        onClicked: bridge.openSpeakerManager()
                        TextMetrics { id: btnSpkMeasure; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; text: bridge.speakerCountText }
                    }


                    StitchPillBtn {
                        property string tbKey: "history"
                        visible: bridge.tbShowHistory
                        labelText: rootWin.tx("📜 紀錄")
                        tipText: rootWin.tx("開啟雙語逐字稿歷史紀錄視窗")
                        implicitWidth: Math.ceil(tmHist.width) + 18
                        onClicked: bridge.toggleDrawer()
                    }


                    // 顯示句數（一般模式 1～8 句；跟設定的「顯示句數」同一個設定）
                    CinStepper {
                        property string tbKey: "lines"
                        objectName: "normalTbLines"
                        visible: rootWin.ntb.lines === true
                        barHeight: rootWin.ctrlH
                        fontPx: Math.max(11, bridge.effFontToolbar - 1)
                        label: rootWin.tx("句數")
                        editable: true
                        inputMin: 1
                        inputMax: 8
                        valueText: String(bridge.maxVisibleLines)
                        tipText: rootWin.tx("一般模式同時顯示幾句字幕（1～8 句，可直接輸入；將自動記憶）")
                        onStepDown: bridge.setQuickMaxVisibleLines(bridge.maxVisibleLines - 1)
                        onStepUp: bridge.setQuickMaxVisibleLines(bridge.maxVisibleLines + 1)
                        onValueEntered: function(val) { bridge.setQuickMaxVisibleLines(val) }
                    }


                    StitchPillBtn {
                        property string tbKey: "original"
                        objectName: "normalTbOriginal"
                        visible: rootWin.ntb.original === true
                        activeState: bridge.showOriginal
                        labelText: bridge.showOriginal ? rootWin.tx("📖 原文：開") : rootWin.tx("📖 原文：關")
                        tipText: bridge.showOriginal ? rootWin.tx("目前顯示外語原文：點擊改成只顯示譯文") : rootWin.tx("目前只顯示譯文：點擊恢復顯示外語原文")
                        implicitWidth: Math.ceil(tmNormalOrig.width) + 18
                        onClicked: bridge.toggleShowOriginal()
                        TextMetrics { id: tmNormalOrig; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; font.bold: true; text: rootWin.wider(rootWin.tx("📖 原文：開"), rootWin.tx("📖 原文：關")) }
                    }


                    // 需求：兩種模式的工具列都可以加「導讀」按鈕（原文顏色導讀開關）
                    StitchPillBtn {
                        property string tbKey: "guide"
                        objectName: "normalTbGuide"
                        visible: rootWin.ntb.guide === true
                        activeState: bridge.sourceReadingGuide
                        labelText: bridge.sourceReadingGuide ? rootWin.tx("🔦 導讀：開") : rootWin.tx("🔦 導讀：關")
                        tipText: bridge.sourceReadingGuide ? rootWin.tx("目前原文會跟著講者講到哪亮到哪：點擊關閉導讀")
                                                           : rootWin.tx("點擊開啟原文顏色導讀：原文跟著講者講到哪亮到哪（要開著原文才看得到）")
                        implicitWidth: Math.ceil(tmNormalGuide.width) + 18
                        onClicked: bridge.toggleReadingGuide()
                        TextMetrics { id: tmNormalGuide; font.family: "Microsoft JhengHei UI"; font.pixelSize: bridge.effFontToolbar; font.bold: true; text: rootWin.wider(rootWin.tx("🔦 導讀：開"), rootWin.tx("🔦 導讀：關")) }
                    }


                    // 字級：直接輸入或 −/+；手動設定字級時會自動關閉一般模式的自適應字體
                    CinStepper {
                        property string tbKey: "font_size"
                        objectName: "normalTbFontSize"
                        visible: rootWin.ntb.font_size === true
                        barHeight: rootWin.ctrlH
                        fontPx: Math.max(11, bridge.effFontToolbar - 1)
                        label: rootWin.tx("字級")
                        editable: true
                        inputMin: 12
                        inputMax: 64
                        valueText: String(bridge.fontAutoFit ? rootWin.activeFontZh : bridge.normalFontPx)
                        tipText: rootWin.tx("一般模式字幕中文字級（12～64 px，可直接輸入）。\n手動指定後會自動關閉「🔠 自適」；原文字級自動依比例縮放。")
                        onStepDown: bridge.setNormalFontPx((bridge.fontAutoFit ? rootWin.activeFontZh : bridge.normalFontPx) - 1)
                        onStepUp: bridge.setNormalFontPx((bridge.fontAutoFit ? rootWin.activeFontZh : bridge.normalFontPx) + 1)
                        onValueEntered: function(val) { bridge.setNormalFontPx(val) }
                    }


                    StitchCombo {
                        property string tbKey: "font_family"
                        objectName: "normalTbFontCombo"
                        visible: rootWin.ntb.font_family === true
                        implicitWidth: 140
                        currentVal: bridge.subtitleFontFamily
                        popupMinWidth: 260
                        previewFont: true
                        tipText: rootWin.tx("字幕字型（原文與譯文；一般與電影模式共用）")
                        itemsModel: bridge.fontFamilyItems
                        onValueChosen: function(val) { bridge.setSubtitleFontFamily(val) }
                    }


                    CinStepper {
                        property string tbKey: "pause"
                        objectName: "normalTbPause"
                        visible: rootWin.ntb.pause === true
                        barHeight: rootWin.ctrlH
                        fontPx: Math.max(11, bridge.effFontToolbar - 1)
                        label: rootWin.tx("停頓")
                        valueText: (bridge.vadSilenceMs / 1000).toFixed(2) + "s"
                        tipText: rootWin.tx("停頓靈敏度：說話停頓超過 ") + (bridge.vadSilenceMs / 1000).toFixed(2) + rootWin.tx(" 秒即斷句並翻譯。\n數值越小越靈敏（更快出字幕，但長句較易被切斷）；滾輪或 −/+ 每次 0.05 秒。")
                        onStepDown: bridge.setVadSilenceMs(bridge.vadSilenceMs - 50)
                        onStepUp: bridge.setVadSilenceMs(bridge.vadSilenceMs + 50)
                    }


                    CinStepper {
                        property string tbKey: "interim"
                        objectName: "normalTbInterim"
                        visible: rootWin.ntb.interim === true
                        barHeight: rootWin.ctrlH
                        fontPx: Math.max(11, bridge.effFontToolbar - 1)
                        label: rootWin.tx("原文")
                        valueText: bridge.interimIntervalS.toFixed(2) + "s"
                        tipText: rootWin.tx("原文更新週期：說話途中每 ") + bridge.interimIntervalS.toFixed(2) + rootWin.tx(" 秒刷新一次即時原文。\n數值越小越即時，但 CPU／GPU 負擔越高（入門電腦建議 1.2 秒以上）。")
                        onStepDown: bridge.setInterimInterval(bridge.interimIntervalS - 0.15)
                        onStepUp: bridge.setInterimInterval(bridge.interimIntervalS + 0.15)
                    }


                    // v3.34 給對方看：複製最新一句的譯文（貼到聊天）、開關只有譯文的字幕分享視窗（v3.37 移到右邊）
                    Button {
                        property string tbKey: "peer_copy"
                        id: peerCopyBtn
                        objectName: "peerCopyBtn"
                        visible: rootWin.ntb.peer_copy === true
                        implicitHeight: rootWin.ctrlH
                        implicitWidth: rootWin.ctrlH + 6
                        enabled: !bridge.isClickThrough
                        ToolTip.visible: hovered
                        ToolTip.delay: 350
                        ToolTip.text: rootWin.withKey("複製最新一句的譯文（到聊天視窗貼上給對方）", "copy_last")
                        onClicked: bridge.copyLatestForPeer()
                        background: Rectangle {
                            radius: 7
                            color: peerCopyBtn.hovered ? rootWin.withAlpha(rootWin.cAccentDeep, 0.5) : "transparent"
                            border.color: rootWin.withAlpha(rootWin.cAccent, 0.7)
                            border.width: 1
                        }
                        contentItem: Text {
                            text: "📋"
                            color: rootWin.cAccent
                            font.pixelSize: Math.max(11, bridge.effFontToolbar)
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                    }

                    Button {
                        property string tbKey: "peer_window"
                        id: peerWinBtn
                        objectName: "peerWinBtn"
                        property bool activeState: bridge.peerWindowOpen
                        visible: rootWin.ntb.peer_window === true
                        implicitHeight: rootWin.ctrlH
                        implicitWidth: rootWin.ctrlH + 6
                        enabled: !bridge.isClickThrough
                        ToolTip.visible: hovered
                        ToolTip.delay: 350
                        ToolTip.text: rootWin.withKey(bridge.peerWindowOpen ? "關閉字幕分享視窗" : "字幕分享視窗：只有譯文，在 Teams 分享這個視窗給對方看", "peer_window")
                        onClicked: bridge.togglePeerWindow()
                        background: Rectangle {
                            radius: 7
                            color: bridge.peerWindowOpen ? rootWin.cAccentDeep : (peerWinBtn.hovered ? rootWin.withAlpha(rootWin.cAccentDeep, 0.5) : "transparent")
                            border.color: rootWin.withAlpha(rootWin.cAccent, 0.7)
                            border.width: 1
                        }
                        contentItem: Text {
                            text: "📺"
                            color: rootWin.cAccent
                            font.pixelSize: Math.max(11, bridge.effFontToolbar)
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                    }

                    // v3.44 會議小幫手（兩種模式都有，鐵則 U36）
                    Button {
                        property string tbKey: "recap"
                        id: recapBtn
                        objectName: "recapBtn"
                        visible: rootWin.ntb.recap === true
                        implicitHeight: rootWin.ctrlH
                        implicitWidth: rootWin.ctrlH + 6
                        enabled: !bridge.isClickThrough
                        ToolTip.visible: hovered
                        ToolTip.delay: 350
                        ToolTip.text: rootWin.withKey("剛剛講了什麼：最近 5 分鐘的重點", "recap")
                        onClicked: bridge.openRecap()
                        background: Rectangle {
                            radius: 7
                            color: recapBtn.hovered ? rootWin.withAlpha(rootWin.cAccentDeep, 0.5) : "transparent"
                            border.color: rootWin.withAlpha(rootWin.cAccent, 0.7)
                            border.width: 1
                        }
                        contentItem: Text {
                            text: "🗒"
                            color: rootWin.cAccent
                            font.pixelSize: Math.max(11, bridge.effFontToolbar)
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                    }

                    Button {
                        property string tbKey: "quick_reply"
                        id: quickReplyBtn
                        objectName: "quickReplyBtn"
                        visible: rootWin.ntb.quick_reply === true
                        implicitHeight: rootWin.ctrlH
                        implicitWidth: rootWin.ctrlH + 6
                        enabled: !bridge.isClickThrough
                        ToolTip.visible: hovered
                        ToolTip.delay: 350
                        ToolTip.text: rootWin.withKey("快速回話：打中文，翻成對方的語言（可複製或念給對方）", "quick_reply")
                        onClicked: bridge.openQuickReply()
                        background: Rectangle {
                            radius: 7
                            color: quickReplyBtn.hovered ? rootWin.withAlpha(rootWin.cAccentDeep, 0.5) : "transparent"
                            border.color: rootWin.withAlpha(rootWin.cAccent, 0.7)
                            border.width: 1
                        }
                        contentItem: Text {
                            text: "💬"
                            color: rootWin.cAccent
                            font.pixelSize: Math.max(11, bridge.effFontToolbar)
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                    }

                    Button {
                        property string tbKey: "region"
                        id: regionBtn
                        objectName: "regionBtn"
                        visible: rootWin.ntb.region === true
                        implicitHeight: rootWin.ctrlH
                        implicitWidth: rootWin.ctrlH + 6
                        enabled: !bridge.isClickThrough
                        ToolTip.visible: hovered
                        ToolTip.delay: 350
                        ToolTip.text: rootWin.withKey("框選翻譯：框住螢幕任一塊（簡報、聊天、網頁），讀出文字再翻譯", "region_translate")
                        onClicked: bridge.startRegionTranslate()
                        background: Rectangle {
                            radius: 7
                            color: regionBtn.hovered ? rootWin.withAlpha(rootWin.cAccentDeep, 0.5) : "transparent"
                            border.color: rootWin.withAlpha(rootWin.cAccent, 0.7)
                            border.width: 1
                        }
                        contentItem: Text {
                            text: "🔍"
                            color: rootWin.cAccent
                            font.pixelSize: Math.max(11, bridge.effFontToolbar)
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                    }


                    // v3.37 線上查字典：查字幕裡反白的字或片語（反白在字上按住拖曳、或雙擊一個詞）
                    Button {
                        property string tbKey: "dictionary"
                        id: dictBtn
                        objectName: "normalTbDict"
                        visible: bridge.tbShowDictionary
                        implicitHeight: rootWin.ctrlH
                        implicitWidth: rootWin.ctrlH + 6
                        enabled: !bridge.isClickThrough
                        ToolTip.visible: hovered
                        ToolTip.delay: 350
                        ToolTip.text: rootWin.dictTip()
                        onClicked: bridge.lookupDictionary(rootWin.lookupText)
                        background: Rectangle {
                            radius: 7
                            color: dictBtn.hovered ? rootWin.withAlpha(rootWin.cAccentDeep, 0.5) : "transparent"
                            border.color: rootWin.withAlpha(rootWin.cAccent, 0.7)
                            border.width: 1
                        }
                        contentItem: Text {
                            text: "📚"
                            color: rootWin.cAccent
                            font.pixelSize: Math.max(11, bridge.effFontToolbar)
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                        }
                    }
                }

                TbArranger {
                    objectName: "normalTbArranger"
                    anchors.fill: controlDeck
                    flow: controlDeck
                    cinema: false
                }
            }

            // --- 頂部背景準備進度條（僅一般模式顯示）---
            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 3
                visible: !rootWin.isCinema && (!bridge.isReady || bridge.isBusy)
                radius: 2
                color: rootWin.withAlpha(rootWin.cBorder, 0.5)
                clip: true

                Rectangle {
                    height: parent.height
                    radius: 2
                    width: bridge.isBusy && bridge.isReady
                           ? parent.width * 0.45
                           : Math.max(12, parent.width * Math.max(0.05, Math.min(1.0, bridge.prepareProgress)))
                    color: bridge.isReady ? rootWin.cAccent : "#F59E0B"
                    Behavior on width { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
                }
            }

            // ================================================================
            // 字幕顯示區（同時支援一般演播室卡片 & 電影模式無邊框字幕）
            // ================================================================
            Item {
                id: subViewport
                objectName: "subViewport"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true

                onWidthChanged: rootWin.scheduleAutoFit(false, false)
                onHeightChanged: rootWin.scheduleAutoFit(false, false)

                Rectangle {
                    id: abortBanner
                    anchors { top: parent.top; left: parent.left; right: parent.right }
                    z: 10
                    visible: bridge.abortAlertVisible
                    height: visible ? Math.max(30, abortBannerTxt.implicitHeight + 12) : 0
                    radius: 8
                    color: rootWin.cDangerBg
                    border.color: rootWin.cDanger
                    border.width: 1.5

                    Text {
                        id: abortBannerTxt
                        anchors.centerIn: parent
                        width: parent.width - 18
                        text: bridge.abortAlertText
                        color: rootWin.cDangerText
                        font.family: "Microsoft JhengHei UI"
                        font.pixelSize: Math.max(12, bridge.effFontToolbar)
                        font.bold: true
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.WordWrap
                    }
                }

                // v3.15 專有名詞建議（一般模式、非滑鼠穿透；一次一項，按「加入」或「不用了」）
                Rectangle {
                    id: termSuggestBar
                    objectName: "termSuggestBar"
                    anchors { top: abortBanner.visible ? abortBanner.bottom : parent.top; left: parent.left; right: parent.right; margins: 4 }
                    z: 10
                    visible: bridge.termSuggestText.length > 0 && !rootWin.isCinema && !bridge.isClickThrough
                    height: visible ? Math.max(32, termSuggestRow.implicitHeight + 10) : 0
                    radius: 8
                    color: rootWin.cBgPill
                    border.color: rootWin.cAccent
                    border.width: 1
                    RowLayout {
                        id: termSuggestRow
                        anchors.fill: parent
                        anchors.leftMargin: 10
                        anchors.rightMargin: 6
                        spacing: 6
                        Text {
                            Layout.fillWidth: true
                            text: bridge.termSuggestText
                            color: rootWin.cTextPrimary
                            font.family: "Microsoft JhengHei UI"
                            font.pixelSize: Math.max(12, bridge.effFontToolbar)
                            wrapMode: Text.WordWrap
                        }
                        HintBtn {
                            objectName: "termSuggestAccept"
                            primary: true
                            text: rootWin.tx("加入")
                            onClicked: bridge.acceptTermSuggestion()
                        }
                        HintBtn {
                            objectName: "termSuggestDismiss"
                            text: rootWin.tx("不用了")
                            onClicked: bridge.dismissTermSuggestion()
                        }
                    }
                }

                // v3.20.1 來源設定跟實際聽到的語言不同（不打擾：連續兩句才出現，一鍵改來源或「不用了」）
                Rectangle {
                    id: langHintBar
                    objectName: "langHintBar"
                    anchors { top: termSuggestBar.visible ? termSuggestBar.bottom : (abortBanner.visible ? abortBanner.bottom : parent.top); left: parent.left; right: parent.right; margins: 4 }
                    z: 11
                    visible: bridge.langHintText.length > 0 && !bridge.isClickThrough
                    height: visible ? Math.max(30, langHintRow.implicitHeight + 8) : 0
                    radius: 8
                    color: rootWin.cBgPill
                    border.color: rootWin.cAccent
                    border.width: 1
                    RowLayout {
                        id: langHintRow
                        anchors.fill: parent
                        anchors.leftMargin: 10
                        anchors.rightMargin: 6
                        spacing: 6
                        Text {
                            Layout.fillWidth: true
                            text: "🌐 " + bridge.langHintText
                            color: rootWin.cTextPrimary
                            font.family: "Microsoft JhengHei UI"
                            font.pixelSize: Math.max(12, bridge.effFontToolbar)
                            wrapMode: Text.WordWrap
                        }
                        HintBtn {
                            objectName: "langHintAccept"
                            primary: true
                            text: bridge.langHintAction
                            onClicked: bridge.acceptLangHint()
                        }
                        HintBtn {
                            objectName: "langHintDismiss"
                            text: rootWin.tx("不用了")
                            onClicked: bridge.dismissLangHint()
                        }
                    }
                }

                // v3.23 隱藏時省電：恢復顯示時，隱藏期間的句子比畫面上多 → 提示一次，按一下在逐字稿看（跳到第一句）
                Rectangle {
                    id: hiddenMissedBar
                    objectName: "hiddenMissedBar"
                    anchors { top: langHintBar.visible ? langHintBar.bottom : (termSuggestBar.visible ? termSuggestBar.bottom : (abortBanner.visible ? abortBanner.bottom : parent.top)); left: parent.left; right: parent.right; margins: 4 }
                    z: 11
                    visible: bridge.hiddenMissedText.length > 0 && !bridge.isClickThrough
                    height: visible ? Math.max(30, hiddenMissedRow.implicitHeight + 8) : 0
                    radius: 8
                    color: rootWin.cBgPill
                    border.color: rootWin.cAccent
                    border.width: 1
                    RowLayout {
                        id: hiddenMissedRow
                        anchors.fill: parent
                        anchors.leftMargin: 6
                        anchors.rightMargin: 6
                        spacing: 6
                        HintBtn {
                            objectName: "hiddenMissedShow"
                            Layout.fillWidth: true
                            text: "🕘 " + bridge.hiddenMissedText
                            onClicked: bridge.showHiddenMissed()
                        }
                        HintBtn {
                            objectName: "hiddenMissedDismiss"
                            text: "✕"
                            onClicked: bridge.dismissHiddenMissed()
                        }
                    }
                }

                // v3.29 內顯語音辨識加速包（鐵則 U27：寫清楚大小，使用者按了才下載；「不用了」記住不再問）
                Rectangle {
                    id: igpuHintBar
                    objectName: "igpuHintBar"
                    anchors { top: hiddenMissedBar.visible ? hiddenMissedBar.bottom : (langHintBar.visible ? langHintBar.bottom : (termSuggestBar.visible ? termSuggestBar.bottom : (abortBanner.visible ? abortBanner.bottom : parent.top))); left: parent.left; right: parent.right; margins: 4 }
                    z: 11
                    visible: bridge.igpuHintText.length > 0 && !bridge.isClickThrough
                    height: visible ? Math.max(30, igpuHintRow.implicitHeight + 8) : 0
                    radius: 8
                    color: rootWin.cBgPill
                    border.color: rootWin.cAccent
                    border.width: 1
                    RowLayout {
                        id: igpuHintRow
                        anchors.fill: parent
                        anchors.leftMargin: 10
                        anchors.rightMargin: 6
                        spacing: 6
                        Text {
                            Layout.fillWidth: true
                            text: "⚡ " + bridge.igpuHintText
                            color: rootWin.cTextPrimary
                            font.family: "Microsoft JhengHei UI"
                            font.pixelSize: Math.max(12, bridge.effFontToolbar)
                            wrapMode: Text.WordWrap
                        }
                        HintBtn {
                            objectName: "igpuHintAccept"
                            primary: true
                            text: bridge.igpuHintAction
                            onClicked: bridge.acceptIgpuHint()
                        }
                        HintBtn {
                            objectName: "igpuHintDismiss"
                            text: rootWin.tx("不用了")
                            onClicked: bridge.dismissIgpuHint()
                        }
                    }
                }

                // v3.47 通知列：這台電腦負擔偏重（資源及格線）、本機 LLM 沒開；按了才改設定（U1、U33）
                Rectangle {
                    id: noticeBar
                    objectName: "noticeBar"
                    anchors { top: igpuHintBar.visible ? igpuHintBar.bottom : (hiddenMissedBar.visible ? hiddenMissedBar.bottom : (langHintBar.visible ? langHintBar.bottom : (termSuggestBar.visible ? termSuggestBar.bottom : (abortBanner.visible ? abortBanner.bottom : parent.top)))); left: parent.left; right: parent.right; margins: 4 }
                    z: 11
                    visible: bridge.noticeText.length > 0 && !bridge.isClickThrough
                    height: visible ? Math.max(30, noticeRow.implicitHeight + 8) : 0
                    radius: 8
                    color: rootWin.cBgPill
                    border.color: rootWin.cAccent
                    border.width: 1
                    RowLayout {
                        id: noticeRow
                        anchors.fill: parent
                        anchors.leftMargin: 10
                        anchors.rightMargin: 6
                        spacing: 6
                        Text {
                            Layout.fillWidth: true
                            text: "💡 " + bridge.noticeText
                            color: rootWin.cTextPrimary
                            font.family: "Microsoft JhengHei UI"
                            font.pixelSize: Math.max(12, bridge.effFontToolbar)
                            wrapMode: Text.WordWrap
                        }
                        HintBtn {
                            objectName: "noticeAccept"
                            primary: true
                            visible: bridge.noticeAction.length > 0
                            text: bridge.noticeAction
                            onClicked: bridge.acceptNotice()
                        }
                        HintBtn {
                            objectName: "noticeDismiss"
                            text: bridge.noticeDismiss
                            onClicked: bridge.dismissNotice()
                        }
                    }
                }

                // 電影模式空狀態提示（極簡單行居中，可拖曳視窗任意處移動）
                Text {
                    objectName: "cinemaEmptyHint"
                    visible: rootWin.isCinema && rootWin.showCinemaHint
                    opacity: rootWin.cinFade
                    anchors.centerIn: parent
                    width: parent.width - 16
                    text: bridge.isRunning
                          ? (rootWin.tx("🎬 電影模式監聽中（") + cmbSource.displayText + " → " + cmbDstLang.displayText + rootWin.tx("）｜拖曳視窗任意處移動"))
                          : (bridge.isReady
                             ? rootWin.tx("🎬 電影模式已就緒 — 直接按住拖曳任意處移動，或於上方工具列點 ▶ 開始翻譯")
                             : ("⏳ " + bridge.prepareStepText))
                    color: rootWin.cTextPrimary
                    style: (bridge.overlayOpacity < 0.45 && !rootWin.isLightSkin) ? Text.Outline : Text.Normal
                    styleColor: "#000000"
                    font.family: "Microsoft JhengHei UI"
                    font.pixelSize: Math.max(12, Math.min(18, rootWin.activeFontZh))
                    font.bold: true
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WordWrap
                }

                // 一般模式引導與背景進度面板（尚未有字幕時顯示）
                Rectangle {
                    anchors.centerIn: parent
                    width: Math.min(parent.width - 24, 650)
                    implicitHeight: onboardCol.implicitHeight + 22
                    radius: 12
                    objectName: "normalEmptyHint"
                    visible: !rootWin.isCinema && rootWin.showEmptyHint
                    color: rootWin.withAlpha(rootWin.cBgCard, Math.max(0.32, Math.min(0.92, bridge.overlayOpacity + 0.04)))
                    border.color: rootWin.withAlpha(rootWin.cBorderSubtle, 0.8)
                    border.width: 1

                    ColumnLayout {
                        id: onboardCol
                        anchors.fill: parent
                        anchors.margins: 12
                        spacing: 10

                        Text {
                            Layout.fillWidth: true
                            text: bridge.isRunning
                                  ? (rootWin.tx("🎙 正在即時監聽「") + cmbSource.displayText + rootWin.tx("」翻譯中…"))
                                  : (bridge.isReady
                                     ? rootWin.tx("✅ 背景模型與音訊已就緒！現在可點擊「▶ 開始翻譯」")
                                     : rootWin.tx("⏳ 背景正在初始化翻譯元件，完成後即可點擊「▶ 開始翻譯」"))
                            color: bridge.isRunning ? rootWin.cAccent : (bridge.isReady ? rootWin.cSecondary : "#F59E0B")
                            font.family: "Microsoft JhengHei UI"
                            font.pixelSize: Math.max(14, rootWin.activeFontOrig + 1)
                            font.bold: true
                            horizontalAlignment: Text.AlignHCenter
                            wrapMode: Text.WordWrap
                        }

                        Rectangle {
                            Layout.fillWidth: true
                            visible: !bridge.isReady
                            radius: 8
                            color: rootWin.withAlpha(rootWin.cBgHeader, 0.72)
                            border.color: rootWin.withAlpha("#F59E0B", 0.42)
                            border.width: 1
                            implicitHeight: prepCol.implicitHeight + 16

                            ColumnLayout {
                                id: prepCol
                                anchors.fill: parent
                                anchors.margins: 8
                                spacing: 6

                                RowLayout {
                                    Layout.fillWidth: true
                                    Text {
                                        Layout.fillWidth: true
                                        text: bridge.prepareStepText
                                        color: rootWin.cTextPrimary
                                        font.family: "Microsoft JhengHei UI"
                                        font.pixelSize: Math.max(12, bridge.effFontToolbar)
                                        elide: Text.ElideRight
                                    }
                                    Text {
                                        text: Math.round(bridge.prepareProgress * 100) + "%"
                                        color: "#FBBF24"
                                        font.family: "Microsoft JhengHei UI"
                                        font.pixelSize: Math.max(12, bridge.effFontToolbar)
                                        font.bold: true
                                    }
                                }

                                Rectangle {
                                    Layout.fillWidth: true
                                    height: 6
                                    radius: 3
                                    color: rootWin.cBorder
                                    Rectangle {
                                        height: parent.height
                                        radius: 3
                                        width: Math.max(8, parent.width * Math.max(0.05, Math.min(1.0, bridge.prepareProgress)))
                                        color: "#F59E0B"
                                        Behavior on width { NumberAnimation { duration: 180 } }
                                    }
                                }

                                Flow {
                                    Layout.fillWidth: true
                                    spacing: 12
                                    Repeater {
                                        model: [
                                            { step: 1, title: rootWin.tx("1. GPU / 音訊") },
                                            { step: 2, title: rootWin.tx("2. 語音偵測") },
                                            { step: 3, title: rootWin.tx("3. Whisper 模型") },
                                            { step: 4, title: rootWin.tx("4. 翻譯引擎") }
                                        ]
                                        Text {
                                            property bool isDone: bridge.prepareStage > modelData.step || (bridge.isReady && bridge.prepareStage >= modelData.step)
                                            property bool isCurr: !bridge.isReady && bridge.prepareStage === modelData.step
                                            text: (isDone ? "✓ " : (isCurr ? "⏳ " : "○ ")) + modelData.title
                                            color: isDone ? rootWin.cAccent : (isCurr ? "#FBBF24" : rootWin.cTextSecondary)
                                            font.family: "Microsoft JhengHei UI"
                                            font.pixelSize: Math.max(11, bridge.effFontStatus)
                                            font.bold: isCurr
                                        }
                                    }
                                }
                            }
                        }

                        Text {
                            Layout.fillWidth: true
                            text: bridge.isRunning
                                  ? rootWin.tx("偵測到對話聲音時會立即顯示原文與譯文（") + cmbDstLang.displayText + rootWin.tx("）。若需切換來源或翻譯引擎，直接從上方群組工具列切換即可無縫生效。")
                                  : (bridge.isReady
                                     ? (rootWin.tx("目前音訊來源：「") + cmbSource.displayText + rootWin.tx("」｜目的語言：「") + cmbDstLang.displayText + rootWin.tx("」｜可隨時切換右下「🎬 電影模式」或更換皮膚配色。"))
                                     : rootWin.tx("背景準備期間請稍候數秒，就緒後即可開始翻譯。"))
                            color: rootWin.cTextSecondary
                            font.family: "Microsoft JhengHei UI"
                            font.pixelSize: Math.max(12, bridge.effFontToolbar)
                            horizontalAlignment: Text.AlignHCenter
                            wrapMode: Text.WordWrap
                            lineHeight: 1.38
                        }
                    }
                }

                // 電影模式全區拖曳感應層（位於字幕卡上方、電影工具列下方與邊框縮放熱區下方，保證點擊視窗任何文字／空白皆可直接拖曳）
                MouseArea {
                    id: cinemaBodyDragArea
                    objectName: "cinemaBodyDragArea"
                    anchors.fill: parent
                    z: 5
                    acceptedButtons: Qt.LeftButton
                    enabled: rootWin.isCinema && !bridge.isClickThrough
                    cursorShape: Qt.SizeAllCursor
                    onPressed: if (!rootWin.isMax) rootWin.startSystemMove()
                    // v3.37：字上不接（讓給反白），字旁邊的空白、卡片底色、視窗空白照樣拖曳
                    containmentMask: QtObject {
                        function contains(p: point): bool {
                            return p.x >= 0 && p.y >= 0 && p.x <= cinemaBodyDragArea.width && p.y <= cinemaBodyDragArea.height
                                   && !rootWin.glyphUnder(cinemaBodyDragArea, p.x, p.y)
                        }
                    }
                }

                // 字幕清單（BottomToTop + 支援演播室卡片與電影透明字幕條雙排版）
                ListView {
                    id: subtitleList
                    objectName: "subtitleList"
                    anchors.fill: parent
                    visible: count > 0
                    model: subtitleModel
                    verticalLayoutDirection: ListView.BottomToTop
                    spacing: rootWin.isCinema ? 4 : 7
                    clip: true
                    interactive: !bridge.isClickThrough && !rootWin.isCinema
                    boundsBehavior: Flickable.StopAtBounds

                    onContentHeightChanged: rootWin.scheduleAutoFit(true, true)
                    onCountChanged: rootWin.scheduleAutoFit(true, false)
                    // v3.11：不要加 displaced 位移動畫。動畫期間上一張卡定稿變高（譯文晚到）時位置不會重算，
                    // 長譯文會一直被下一張卡蓋住（tests/test_card_layout.py 串流情境可重現）。


                    delegate: Rectangle {
                        id: cardDel
                        required property int utteranceId
                        required property string original
                        required property string translation
                        required property bool isLive
                        required property string speakerId
                        required property string speakerName
                        required property string speakerColor
                        required property string pending
                        required property bool overflow
                        required property int freshFrom
                        required property var guideMarks  // v3.22.1 導讀節點（Whisper 詞時間）
                        required property bool hiddenByClear  // v3.24 字幕自動消失＝只藏起來（U22），模型照常運作
                        required property string alert  // v3.44 會議小幫手："name" 叫到你、"ask" 問你、"question" 別人的問句
                        visible: !hiddenByClear

                        // v3.14：講太密時暫時多留的舊句子（淡化），停留時間到就收掉
                        opacity: overflow ? 0.5 : 1.0

                        readonly property bool useHalo: rootWin.isCinema && rootWin.effOpacity < 0.45
                        // v3.37：這張卡上（卡片座標）這一點是不是在原文或譯文的字上
                        function overGlyph(px, py) {
                            if (alertChip.visible) {  // v3.54：電影模式的拖曳區讓出「❓ 問你」（按了看建議回答）
                                var c = alertChip.mapFromItem(cardDel, px, py)
                                if (c.x >= 0 && c.y >= 0 && c.x <= alertChip.width && c.y <= alertChip.height)
                                    return true
                            }
                            var a = selOrig.mapFromItem(cardDel, px, py)
                            if (selOrig.overGlyph(a.x, a.y))
                                return true
                            var b = selTr.mapFromItem(cardDel, px, py)
                            return selTr.overGlyph(b.x, b.y)
                        }

                        // 右鍵點字幕（v3.15）：輕量選單 👍／👎（進行中的卡也能按）、✏ 修正這句、📘 加入專有名詞
                        // （選單是 Qt 原生 QMenu，不會被小視窗裁掉；電影模式的左鍵拖曳區不接右鍵，事件會傳到這裡）
                        MouseArea {
                            anchors.fill: parent
                            acceptedButtons: Qt.RightButton
                            enabled: !bridge.isClickThrough && original.length > 0
                            onClicked: bridge.cardMenu(utteranceId, original, translation, isLive)
                        }

                        width: subtitleList.width
                        implicitHeight: hiddenByClear ? 0 : cardCol.implicitHeight + (rootWin.isCinema ? 6 : 14)
                        height: implicitHeight
                        radius: rootWin.isCinema ? 8 : 10
                        color: rootWin.isCinema
                               ? (rootWin.effOpacity < 0.08 ? "transparent" : rootWin.withAlpha(isLive ? rootWin.cBgCardLive : rootWin.cBgCard, Math.min(0.92, rootWin.isLightSkin ? Math.max(0.82, rootWin.effOpacity) : rootWin.effOpacity * 0.78)))
                               : rootWin.withAlpha(isLive ? rootWin.cBgCardLive : rootWin.cBgCard, Math.max(rootWin.isLightSkin ? 0.88 : 0.24, Math.min(0.97, bridge.overlayOpacity + 0.08)))
                        border.color: alert.length > 0
                                      ? rootWin.cAlert
                                      : (rootWin.isCinema
                                         ? "transparent"
                                         : (isLive ? rootWin.withAlpha(rootWin.cAccent, 0.55) : rootWin.withAlpha(rootWin.cBorderSubtle, 0.55)))
                        border.width: alert.length > 0 ? 2 : (rootWin.isCinema ? 0 : 1)

                        // 左側 3px 講者顏色垂直識別線（一般模式顯示，電影模式保留居中簡潔）
                        Rectangle {
                            visible: !rootWin.isCinema
                            width: 3
                            height: parent.height - 12
                            anchors.left: parent.left
                            anchors.leftMargin: 5
                            anchors.verticalCenter: parent.verticalCenter
                            radius: 2
                            color: speakerName.length > 0 ? speakerColor : (isLive ? rootWin.cAccent : rootWin.withAlpha(rootWin.cSecondary, 0.42))
                        }

                        ColumnLayout {
                            id: cardCol
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.top: parent.top
                            anchors.margins: rootWin.isCinema ? 3 : 7
                            anchors.leftMargin: rootWin.isCinema ? 8 : 15
                            anchors.rightMargin: rootWin.isCinema ? 8 : 10
                            spacing: rootWin.isCinema ? 2 : 3

                            // v3.44 會議小幫手：叫到你／問你（兩種模式都顯示）
                            Rectangle {
                                id: alertChip
                                objectName: "cardAlert"
                                visible: alert.length > 0
                                Layout.alignment: rootWin.isCinema ? Qt.AlignHCenter : Qt.AlignLeft
                                radius: 5
                                color: rootWin.cAlert
                                implicitHeight: alertTxt.implicitHeight + 4
                                implicitWidth: alertTxt.implicitWidth + alertBulb.implicitWidth + 17
                                Text {
                                    id: alertTxt
                                    anchors.left: parent.left
                                    anchors.leftMargin: 6
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: alert === "name" ? rootWin.tx("🔔 叫到你") : (alert === "ask" ? rootWin.tx("❓ 問你") : rootWin.tx("❓ 提問"))
                                    color: rootWin.cAlertText
                                    font.family: "Microsoft JhengHei UI"
                                    font.pixelSize: Math.max(10, rootWin.activeFontOrig - 1)
                                    font.bold: true
                                }
                                Text {
                                    id: alertBulb
                                    objectName: "cardAlertBulb"
                                    anchors.right: parent.right
                                    anchors.rightMargin: 6
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: "💡"
                                    font.pixelSize: Math.max(10, rootWin.activeFontOrig - 2)
                                }
                                // v3.54：按一下看建議回答（一般視窗、背景做事，不會卡住字幕，#70）
                                MouseArea {
                                    id: alertChipArea
                                    objectName: "cardAlertArea"
                                    anchors.fill: parent
                                    enabled: !bridge.isClickThrough
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: bridge.suggestReplies(utteranceId)
                                    ToolTip.visible: containsMouse
                                    ToolTip.delay: 500
                                    ToolTip.text: rootWin.tx("💡 建議回答：列出幾句可以直接回的話（複製或念給對方）")
                                }
                            }

                            RowLayout {
                                visible: !rootWin.isCinema && bridge.showSpeakerName && speakerName.length > 0
                                Layout.alignment: Qt.AlignLeft
                                spacing: 6

                                Rectangle {
                                    id: speakerPill
                                    radius: 5
                                    color: rootWin.withAlpha(rootWin.cBgHeader, 0.88)
                                    border.color: speakerColor
                                    border.width: 1
                                    implicitHeight: spkTxt.implicitHeight + 4
                                    implicitWidth: spkRow.implicitWidth + 12

                                    Row {
                                        id: spkRow
                                        anchors.centerIn: parent
                                        spacing: 5
                                        Rectangle {
                                            width: 6
                                            height: 6
                                            radius: 3
                                            anchors.verticalCenter: parent.verticalCenter
                                            color: speakerColor
                                        }
                                        Text {
                                            id: spkTxt
                                            text: rootWin.tx(speakerName)
                                            color: rootWin.cTextPrimary
                                            font.family: "Microsoft JhengHei UI"
                                            font.pixelSize: Math.max(9, rootWin.activeFontOrig - 1)
                                            font.bold: true
                                        }
                                    }

                                    MouseArea {
                                        anchors.fill: parent
                                        enabled: !bridge.isClickThrough
                                        cursorShape: Qt.PointingHandCursor
                                        // v3.11：左鍵改名；右鍵選單（改名／與…合併），不再落到卡片的「加入專有名詞」
                                        acceptedButtons: Qt.LeftButton | Qt.RightButton
                                        onClicked: (mouse) => {
                                            if (mouse.button === Qt.RightButton)
                                                bridge.speakerMenu(speakerId, speakerName)
                                            else
                                                bridge.assignSpeakerQuick(speakerId, speakerName)
                                        }
                                    }
                                }

                                Rectangle {
                                    visible: isLive && !rootWin.isCinema
                                    radius: 4
                                    color: rootWin.withAlpha(rootWin.cAccentDeep, 0.22)
                                    border.color: rootWin.withAlpha(rootWin.cAccent, 0.55)
                                    border.width: 1
                                    implicitWidth: liveTagTxt.implicitWidth + 10
                                    implicitHeight: liveTagTxt.implicitHeight + 2
                                    Text {
                                        id: liveTagTxt
                                        anchors.centerIn: parent
                                        text: "LIVE"
                                        color: rootWin.cAccent
                                        font.family: "Consolas"
                                        font.pixelSize: Math.max(9, rootWin.activeFontOrig - 3)
                                        font.bold: true
                                    }
                                }
                            }

                            Text {
                                objectName: "cardOriginal"
                                Layout.fillWidth: true
                                // v3.23：勾了「同時顯示原文與譯文對照」就一定顯示原文，聽到的語言跟設定不同、譯文跟原文一樣也照顯示
                                // （v3.9.0 起同語言時藏起原文，需求：使用者的設定優先）
                                visible: bridge.showOriginal && original.length > 0 && !(rootWin.isCinema && subViewport.height < 76)
                                // v3.14 原文顏色導讀（設定開啟時）：剛辨識到的字全亮，較舊的字半透明
                                // v3.23：分界逐字平滑往前推（兩三個字一跳很難讀）。辨識結果一次多幾個字時，
                                // 用上一次更新到這次的間隔當動畫時間，分界就照說話速度一個字一個字前進；只往前、不往回。
                                id: cardOrigText
                                // v3.23 導讀路線由 Python（GuidePlan）規劃：guideMarks＝[[字元位置, 該走到的時間 epoch 毫秒], ...]，
                                // 這裡照節點線性往前推。有 Whisper 詞時間就跟著講者的節奏，晚到的詞用追趕速度補上；
                                // 定稿卡也會一路跑到句尾才變回單一顏色（鐵則 U23：導讀開著每一句都要跑，可以快、可以慢，不能沒跑）。
                                property real guideShown: 0
                                readonly property int guideAt: Math.min(Math.floor(guideShown), original.length)
                                property var guideQueue: []
                                readonly property bool guideTimed: guideMarks !== undefined && guideMarks !== null && guideMarks.length > 0
                                readonly property var guideMarksIn: guideMarks
                                onGuideMarksInChanged: guideReplan()
                                Component.onCompleted: guideReplan()
                                function guidePosAt(now) {
                                    var k = guideMarks
                                    if (now <= k[0][1])
                                        return k[0][0]
                                    for (var i = 1; i < k.length; i++)
                                        if (now < k[i][1])
                                            return k[i - 1][0] + (k[i][0] - k[i - 1][0]) * ((now - k[i - 1][1]) / Math.max(1, k[i][1] - k[i - 1][1]))
                                    return k[k.length - 1][0]
                                }
                                function guideReplan() {
                                    guideAnim.stop()
                                    if (!guideTimed) {
                                        guideQueue = []
                                        guideShown = 0
                                        return
                                    }
                                    var now = Date.now()
                                    guideShown = Math.min(guidePosAt(now), original.length)
                                    var q = []
                                    for (var i = 0; i < guideMarks.length; i++)
                                        if (guideMarks[i][1] > now && guideMarks[i][0] > guideShown)
                                            q.push(guideMarks[i])
                                    guideQueue = q
                                    guideStep()
                                }
                                function guideStep() {
                                    if (guideQueue.length === 0)
                                        return
                                    var m = guideQueue[0]
                                    guideQueue = guideQueue.slice(1)
                                    guideAnim.from = guideShown
                                    guideAnim.to = Math.min(m[0], original.length)
                                    guideAnim.duration = Math.max(16, m[1] - Date.now())
                                    guideAnim.start()
                                }
                                NumberAnimation { id: guideAnim; target: cardOrigText; property: "guideShown"; easing.type: Easing.Linear
                                                  onFinished: cardOrigText.guideStep() }
                                readonly property bool rtl: rootWin.isRtl(original)
                                readonly property string mark: rtl ? "\u200f" : ""
                                readonly property real guideFrac: guideShown - Math.floor(guideShown)
                                readonly property bool guide: bridge.sourceReadingGuide && guideTimed && guideShown > 0 && (isLive || guideShown < original.length)
                                textFormat: guide ? Text.StyledText : Text.PlainText
                                text: guide
                                      ? (mark + "<font color='" + rootWin.guideDimColor + "'>" + rootWin.escapeStyled(original.substring(0, guideAt)) + "</font>"
                                         + (guideAt < original.length
                                            ? ("<font color='" + rootWin.guideMix(guideFrac) + "'>" + rootWin.escapeStyled(original.charAt(guideAt)) + "</font>"
                                               + "<font color='" + rootWin.guideFreshColor + "'>" + rootWin.escapeStyled(original.substring(guideAt + 1)) + "</font>")
                                            : ""))
                                      : (mark + original)
                                color: isLive ? rootWin.cSecondary : rootWin.cTextSecondary
                                style: useHalo ? Text.Outline : Text.Normal
                                styleColor: rootWin.isLightSkin ? "#FFFFFF" : "#000000"
                                font.family: bridge.subtitleFontFamily
                                font.pixelSize: rootWin.activeFontOrig
                                horizontalAlignment: rootWin.isCinema ? Text.AlignHCenter : (rtl ? Text.AlignRight : Text.AlignLeft)  // v3.24 U24：電影模式置中（擺視窗有參考點），一般模式靠左（v4.0.11 阿拉伯文靠右）；一行放得下才不換行
                                wrapMode: Text.WordWrap
                                SelText { id: selOrig; objectName: "selOriginal"; plain: original; rtl: cardOrigText.rtl; px: rootWin.activeFontOrig }
                            }

                            Text {
                                id: cardTrText
                                objectName: "cardTranslation"
                                Layout.fillWidth: true
                                readonly property bool rtl: rootWin.isRtl(translation + pending)
                                readonly property string mark: rtl ? "\u200f" : ""
                                // v3.14：已定稿的譯文白字（cTextPrimary），尾段預翻譯與「⋯」橘字
                                readonly property string liveColor: rootWin.isLightSkin ? rootWin.cAccent : "#FBBF24"
                                readonly property string rawTr: isLive
                                      ? (translation.length > 0 || pending.length > 0
                                         ? (translation + (translation.length > 0 && pending.length > 0 && !rootWin.isCjkTarget ? " " : "") + pending + " ⋯")
                                         : rootWin.tx("即時辨識中，停頓即翻譯 ⋯"))
                                      : translation
                                readonly property string liveHtml: (translation.length > 0 || pending.length > 0)
                                      ? (rootWin.escapeStyled(translation)
                                         + "<font color='" + liveColor + "'>"
                                         + (translation.length > 0 && pending.length > 0 && !rootWin.isCjkTarget ? " " : "")
                                         + rootWin.escapeStyled(pending) + " ⋯</font>")
                                      : ("<font color='" + liveColor + "'>" + rootWin.escapeStyled(rootWin.tx("即時辨識中，停頓即翻譯 ⋯")) + "</font>")
                                readonly property string inlineSpk: (rootWin.isCinema && bridge.showSpeakerName && speakerName.length > 0)
                                      ? ("<font color='" + speakerColor + "'><b>[" + rootWin.escapeStyled(rootWin.tx(speakerName)) + "]</b></font> ")
                                      : ""
                                textFormat: (rootWin.isCinema || isLive) ? Text.StyledText : Text.PlainText
                                text: mark + (isLive ? (inlineSpk + liveHtml) : (rootWin.isCinema ? (inlineSpk + rootWin.escapeStyled(rawTr)) : rawTr))
                                color: rootWin.cTextPrimary
                                style: useHalo ? Text.Outline : Text.Normal
                                styleColor: rootWin.isLightSkin ? "#FFFFFF" : "#000000"
                                font.family: bridge.subtitleFontFamily
                                font.pixelSize: rootWin.activeFontZh
                                font.bold: true
                                horizontalAlignment: rootWin.isCinema ? Text.AlignHCenter : (rtl ? Text.AlignRight : Text.AlignLeft)  // v3.24 U24：電影模式置中（擺視窗有參考點），一般模式靠左（v4.0.11 阿拉伯文靠右）；一行放得下才不換行
                                wrapMode: Text.WordWrap
                                // 反白用的純文字＝畫面上的字（電影模式前面的 [講者]、未定稿的橘字與「⋯」都算在內，位置才對得上）
                                SelText {
                                    id: selTr
                                    objectName: "selTranslation"
                                    rtl: cardTrText.rtl
                                    px: rootWin.activeFontZh
                                    bold: true
                                    plain: (rootWin.isCinema && bridge.showSpeakerName && speakerName.length > 0 ? "[" + rootWin.tx(speakerName) + "] " : "")
                                           + (isLive ? (translation.length > 0 || pending.length > 0
                                                        ? (translation + (translation.length > 0 && pending.length > 0 && !rootWin.isCjkTarget ? " " : "") + pending + " ⋯")
                                                        : rootWin.tx("即時辨識中，停頓即翻譯 ⋯"))
                                                     : translation)
                                }
                            }
                        }
                    }
                }
            }

            // ================================================================
            // Footer Telemetry + Keycap Hotkey Hints（僅一般模式顯示）
            // ================================================================
            RowLayout {
                id: footerRow
                visible: !rootWin.isCinema
                Layout.fillWidth: true
                spacing: 8
                Text {
                    text: bridge.backendInfo + (bridge.fontAutoFit ? (rootWin.tx("  |  字級 ") + rootWin.activeFontZh + "px") : "")
                    color: rootWin.cTextSecondary
                    font.family: "Microsoft JhengHei UI"
                    font.pixelSize: bridge.effFontStatus
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                }
                Rectangle {
                    radius: 5
                    color: bridge.isClickThrough ? rootWin.withAlpha("#F59E0B", 0.25) : rootWin.withAlpha(rootWin.cBgPill, 0.85)
                    border.color: bridge.isClickThrough ? "#F59E0B" : rootWin.cBorderSubtle
                    border.width: 1
                    implicitWidth: badgeClickTxt.implicitWidth + 12
                    implicitHeight: badgeClickTxt.implicitHeight + 4
                    Text {
                        id: badgeClickTxt
                        anchors.centerIn: parent
                        text: (rootWin.hkKey("clickthrough").length > 0 ? rootWin.hkKey("clickthrough") + " " : "") + (bridge.isClickThrough ? rootWin.tx("解除穿透") : rootWin.tx("穿透"))
                        color: bridge.isClickThrough ? "#FBBF24" : rootWin.cSecondary
                        font.family: "Microsoft JhengHei UI"
                        font.pixelSize: bridge.effFontStatus
                        font.bold: true
                    }
                }
                Rectangle {
                    radius: 5
                    color: bridge.abortAlertVisible ? rootWin.cDangerBg : rootWin.withAlpha(rootWin.cDangerBg, 0.35)
                    border.color: rootWin.cDanger
                    border.width: 1
                    visible: badgeAbortTxt.text.length > 0
                    implicitWidth: badgeAbortTxt.implicitWidth + 12
                    implicitHeight: badgeAbortTxt.implicitHeight + 4
                    Text {
                        id: badgeAbortTxt
                        anchors.centerIn: parent
                        text: rootWin.hkHint()
                        color: rootWin.cDangerText
                        font.family: "Microsoft JhengHei UI"
                        font.pixelSize: bridge.effFontStatus
                        font.bold: true
                    }
                }
                Text {
                    text: "◢"
                    color: rootWin.cTextSecondary
                    font.family: "Microsoft JhengHei UI"
                    font.pixelSize: bridge.effFontStatus
                }
            }
        }

        // ================================================================
        // 電影模式工具列暫時收起時，滑鼠移入即顯示的恢復小按鈕
        // ================================================================
        Rectangle {
            id: cinemaRestoreChip
            visible: rootWin.isCinema && !rootWin.ctb.visible
            anchors.top: parent.top
            anchors.topMargin: 4
            anchors.right: parent.right
            anchors.rightMargin: 8
            z: 9
            radius: 12
            height: 24
            implicitWidth: restoreRow.implicitWidth + 12
            opacity: (!bridge.isClickThrough && cinemaHover.hovered) ? 0.94 : 0.0
            enabled: opacity > 0.05
            color: rootWin.withAlpha(rootWin.cBgHeader, 0.92)
            border.color: rootWin.cAccent
            border.width: 1
            Behavior on opacity { NumberAnimation { duration: 150 } }

            Row {
                id: restoreRow
                anchors.centerIn: parent
                spacing: 4
                Button {
                    height: 20
                    implicitWidth: restTxt.implicitWidth + 10
                    enabled: !bridge.isClickThrough
                    ToolTip.visible: hovered
                    ToolTip.delay: 300
                    ToolTip.text: rootWin.tx("恢復顯示電影字幕工具列")
                    onClicked: bridge.toggleSubtitleToolbarVisible()
                    background: Rectangle { radius: 8; color: rootWin.cAccentDeep }
                    contentItem: Text {
                        id: restTxt
                        text: rootWin.tx("🧰 顯示工具列")
                        color: rootWin.cAccentText
                        font.family: "Microsoft JhengHei UI"
                        font.pixelSize: 11
                        font.bold: true
                        verticalAlignment: Text.AlignVCenter
                        horizontalAlignment: Text.AlignHCenter
                    }
                }
                Button {
                    height: 20
                    implicitWidth: 46
                    enabled: !bridge.isClickThrough
                    ToolTip.visible: hovered
                    ToolTip.delay: 300
                    ToolTip.text: rootWin.tx("展開還原完整介面")
                    onClicked: bridge.toggleSubtitleMode()
                    background: Rectangle { radius: 8; color: rootWin.cBgPill; border.color: rootWin.cBorder; border.width: 1 }
                    contentItem: Text {
                        text: rootWin.tx("⛶ 展開")
                        color: rootWin.cTextPrimary
                        font.family: "Microsoft JhengHei UI"
                        font.pixelSize: 11
                        verticalAlignment: Text.AlignVCenter
                        horizontalAlignment: Text.AlignHCenter
                    }
                }
                // v3.13：小「1 2 3」句數圖示（工具列收起時也能切換；與工具列「句數」同一個設定）
                Rectangle {
                    objectName: "cinemaChipLines"
                    height: 20
                    implicitWidth: chipLinesRow.implicitWidth + 4
                    radius: 8
                    color: rootWin.cBgPill
                    border.color: rootWin.cBorder
                    border.width: 1
                    Row {
                        id: chipLinesRow
                        anchors.centerIn: parent
                        spacing: 1
                        Repeater {
                            model: [1, 2, 3]
                            Button {
                                id: chipLineBtn
                                required property int modelData
                                objectName: "cinemaChipLine" + modelData
                                property bool current: bridge.maxVisibleLines === modelData
                                height: 16
                                implicitWidth: 15
                                anchors.verticalCenter: parent.verticalCenter
                                enabled: !bridge.isClickThrough
                                ToolTip.visible: hovered
                                ToolTip.delay: 300
                                ToolTip.text: rootWin.tx("在電影模式保留顯示最新 ") + modelData + rootWin.tx(" 句（將自動記憶）")
                                onClicked: bridge.setQuickMaxVisibleLines(modelData)
                                background: Rectangle { radius: 5; color: chipLineBtn.current ? rootWin.cAccentDeep : "transparent" }
                                contentItem: Text {
                                    text: String(modelData)
                                    color: chipLineBtn.current ? rootWin.cAccentText : rootWin.cTextPrimary
                                    font.family: "Microsoft JhengHei UI"
                                    font.pixelSize: 11
                                    font.bold: chipLineBtn.current
                                    horizontalAlignment: Text.AlignHCenter
                                    verticalAlignment: Text.AlignVCenter
                                }
                            }
                        }
                    }
                }
                // v3.13：小「原」圖示：切換是否顯示外語原文（與工具列「📖 原文」、設定同一個值）
                Button {
                    id: cinemaChipOrig
                    objectName: "cinemaChipOrig"
                    height: 20
                    implicitWidth: 24
                    enabled: !bridge.isClickThrough
                    property bool on: bridge.showOriginal
                    ToolTip.visible: hovered
                    ToolTip.delay: 300
                    ToolTip.text: on ? rootWin.tx("目前顯示外語原文：點擊改成只顯示譯文") : rootWin.tx("目前只顯示譯文：點擊恢復顯示外語原文")
                    Accessible.name: ToolTip.text
                    onClicked: bridge.toggleShowOriginal()
                    background: Rectangle {
                        radius: 8
                        color: cinemaChipOrig.on ? rootWin.cAccentDeep : rootWin.cBgPill
                        border.color: cinemaChipOrig.on ? rootWin.cAccent : rootWin.cBorder
                        border.width: 1
                    }
                    contentItem: Text {
                        text: rootWin.tx("原")
                        color: cinemaChipOrig.on ? rootWin.cAccentText : rootWin.cTextSecondary
                        font.family: "Microsoft JhengHei UI"
                        font.pixelSize: 11
                        font.bold: cinemaChipOrig.on
                        font.strikeout: !cinemaChipOrig.on
                        verticalAlignment: Text.AlignVCenter
                        horizontalAlignment: Text.AlignHCenter
                    }
                }
                // v3.13：小「鎖定最上層」圖示（工具列收起時也能切換；與工具列的 📌 置頂、托盤選單同一個設定）
                Button {
                    id: cinemaChipPin
                    objectName: "cinemaChipPin"
                    height: 20
                    implicitWidth: 26
                    enabled: !bridge.isClickThrough
                    checkable: false
                    property bool pinned: bridge.alwaysOnTop
                    ToolTip.visible: hovered
                    ToolTip.delay: 300
                    ToolTip.text: pinned ? rootWin.tx("已鎖定最上層（點擊取消）") : rootWin.tx("鎖定最上層（浮在影片／會議上方）")
                    Accessible.name: ToolTip.text
                    onClicked: bridge.toggleAlwaysOnTop()
                    background: Rectangle {
                        radius: 8
                        color: cinemaChipPin.pinned ? rootWin.cAccentDeep : rootWin.cBgPill
                        border.color: cinemaChipPin.pinned ? rootWin.cAccent : rootWin.cBorder
                        border.width: 1
                    }
                    contentItem: Text {
                        text: "📌"
                        opacity: cinemaChipPin.pinned ? 1.0 : 0.45
                        font.family: "Segoe UI Emoji"
                        font.pixelSize: 11
                        verticalAlignment: Text.AlignVCenter
                        horizontalAlignment: Text.AlignHCenter
                    }
                }
            }
        }

        // 右下角微調抓取識別（電影模式下於滑鼠移入時顯示）
        Text {
            visible: rootWin.isCinema && cinemaHover.hovered && !bridge.isClickThrough
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            anchors.margins: 3
            z: 8
            text: "◢"
            color: rootWin.cAccent
            font.pixelSize: 10
        }

        // 四邊與四角原生系統調整大小熱區
        MouseArea {
            anchors { left: parent.left; right: parent.right; top: parent.top }
            height: 5; z: 12; enabled: !bridge.isClickThrough && !rootWin.isMax
            cursorShape: Qt.SizeVerCursor
            onPressed: rootWin.edgeResize(Qt.TopEdge)
        }
        MouseArea {
            anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
            height: 5; z: 12; enabled: !bridge.isClickThrough && !rootWin.isMax
            cursorShape: Qt.SizeVerCursor
            onPressed: rootWin.edgeResize(Qt.BottomEdge)
        }
        MouseArea {
            anchors { left: parent.left; top: parent.top; bottom: parent.bottom }
            width: 5; z: 12; enabled: !bridge.isClickThrough && !rootWin.isMax
            cursorShape: Qt.SizeHorCursor
            onPressed: rootWin.edgeResize(Qt.LeftEdge)
        }
        MouseArea {
            anchors { right: parent.right; top: parent.top; bottom: parent.bottom }
            width: 5; z: 12; enabled: !bridge.isClickThrough && !rootWin.isMax
            cursorShape: Qt.SizeHorCursor
            onPressed: rootWin.edgeResize(Qt.RightEdge)
        }
        MouseArea {
            anchors { right: parent.right; bottom: parent.bottom }
            width: 16; height: 16; z: 13; enabled: !bridge.isClickThrough && !rootWin.isMax
            cursorShape: Qt.SizeFDiagCursor
            onPressed: rootWin.edgeResize(Qt.RightEdge | Qt.BottomEdge)
        }
        MouseArea {
            anchors { left: parent.left; bottom: parent.bottom }
            width: 16; height: 16; z: 13; enabled: !bridge.isClickThrough && !rootWin.isMax
            cursorShape: Qt.SizeBDiagCursor
            onPressed: rootWin.edgeResize(Qt.LeftEdge | Qt.BottomEdge)
        }
        MouseArea {
            anchors { right: parent.right; top: parent.top }
            width: 16; height: 16; z: 13; enabled: !bridge.isClickThrough && !rootWin.isMax
            cursorShape: Qt.SizeBDiagCursor
            onPressed: rootWin.edgeResize(Qt.RightEdge | Qt.TopEdge)
        }
        MouseArea {
            anchors { left: parent.left; top: parent.top }
            width: 16; height: 16; z: 13; enabled: !bridge.isClickThrough && !rootWin.isMax
            cursorShape: Qt.SizeFDiagCursor
            onPressed: rootWin.edgeResize(Qt.LeftEdge | Qt.TopEdge)
        }
    }

    // v3.46 影片檔雙語字幕：把影片檔拖到字幕視窗上（兩種模式都可以）→ 整部翻好存成同名 .srt
    DropArea {
        id: videoDropArea
        objectName: "videoDropArea"
        anchors.fill: parent
        z: 900
        keys: ["text/uri-list"]
        onEntered: function(drag) { drag.accepted = drag.hasUrls }
        onDropped: function(drop) {
            if (drop.hasUrls) {
                bridge.translateVideoFiles(drop.urls)
                drop.acceptProposedAction()
            }
        }
        Rectangle {
            anchors.fill: parent
            anchors.margins: 4
            visible: videoDropArea.containsDrag
            color: "transparent"
            border.color: rootWin.cAccent
            border.width: 3
            radius: 10
            Rectangle {
                anchors.centerIn: parent
                color: rootWin.cAccent
                radius: 8
                width: dropHint.implicitWidth + 28
                height: dropHint.implicitHeight + 16
                Text {
                    id: dropHint
                    anchors.centerIn: parent
                    text: rootWin.tx("🎬 放開：整部影片翻成雙語 .srt")
                    color: rootWin.cAccentText
                    font.pixelSize: 15
                    font.bold: true
                }
            }
        }
    }
}
