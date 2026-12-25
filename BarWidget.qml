import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// The dragon in the bar. The first page has what is used every day; getting models and data sets is on
// a second one. manage.py does the work and writes how far a download is to a file, so nothing polls.
BarWidget {
  id: root
  moduleName: "blackalice.tinydragon"
  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  readonly property string manager: decodeURIComponent(Qt.resolvedUrl("manage.py").toString().replace(/^file:\/\//, ""))
  property bool popupOpen: false
  property string page: "home" // home, models or sets
  property bool sizes: false   // the sizes of Wikipedia are shown
  property var info: null      // what manage.py status says
  property var job: null       // the download, if any
  property bool working: false // starting, stopping or removing
  property string removing: "" // asked to confirm
  readonly property bool running: info !== null && info.running === true
  readonly property bool downloading: job !== null && job.state === "running"
  readonly property color ink: Commons.Color.popups.text
  readonly property var models: info ? info.models : []
  readonly property var usable: models.filter(m => m.here)
  readonly property bool fresh: info !== null && usable.length === 0

  function close() { popupOpen = false }
  function refresh() { if (!probe.running) probe.running = true }
  property bool copied: false // the hotkey's line
  readonly property string hotkey: 'o.bind("SUPER + CTRL + ALT + SHIFT + I", "TinyDragon", { panel = "blackalice.tinydragon" })'
  function show(name) { removing = ""; sizes = false; if (checked !== "checking") checked = ""; content.closeList(); page = name }
  onPopupOpenChanged: { content.closeList(); if (popupOpen) { copied = false; show("home"); refresh() } }

  function run(args) {
    if (action.running) return
    action.command = ["python3", "-I", manager].concat(args)
    working = true
    action.running = true
  }
  function fetch(item) {
    if (downloading) return
    const needs = item.needs || []
    if (needs.length > 0) { inTerminal("omarchy-pkg-add " + needs.join(" ") + " && setsid -f python3 -I " + quoted(manager) + " get " + item.id + " >/dev/null 2>&1"); return }
    job = { id: item.id, step: "", state: "running", done: 0, total: item.size }
    Quickshell.execDetached(["python3", "-I", manager, "get", item.id])
  }
  // Packages need a password, so those are installed where it can be typed.
  function inTerminal(command) {
    Quickshell.execDetached(["omarchy-launch-floating-terminal-with-presentation", command])
    close()
  }
  function quoted(path) { return "'" + path.replace(/'/g, "'\\''") + "'" }
  function gigabytes(bytes) { return Commons.I18n.formatNumber(Math.max(0.1, bytes / 1e9), 1) }
  function size(bytes) { return bytes < 1e8 ? strings.t("sizeSmall").arg(Commons.I18n.formatNumber(Math.ceil(bytes / 1e6), 0)) : strings.t("size").arg(gigabytes(bytes)) }
  // The name of anything that can be downloaded. A model the user added has only an id: "qwen3.5-2b" is Qwen3.5 2B.
  function nameOf(id) {
    if (!info) return ""
    if (id === info.reranker.id) return strings.t("reranker")
    if (id.startsWith("wikipedia-")) return "Wikipedia"
    const known = models.concat(info.sets).find(x => x.id === id)
    if (known && known.name !== id) return known.name
    return id.split("-").map(w => /^e?\d+b$/.test(w) ? w.toUpperCase() : w).join(" ").replace(/^./, c => c.toUpperCase())
  }

  // For hotkeys: omarchy-shell blackalice.tinydragon.menu toggle
  IpcHandler {
    target: "blackalice.tinydragon.menu"
    function toggle(): void { root.popupOpen = !root.popupOpen }
    function stop(): void { root.run(["stop"]) }
  }

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  FileView {
    path: (Quickshell.env("XDG_DATA_HOME") || Quickshell.env("HOME") + "/.local/share") + "/tinydragon/download.json"
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: {
      let m
      try { m = JSON.parse(text()) } catch (e) { return }
      if (!m || typeof m.id !== "string") return
      const before = root.job ? root.job.state : ""
      root.job = { id: m.id, step: String(m.step || ""), state: String(m.state), done: Number(m.done) || 0, total: Number(m.total) || 0, problem: String(m.problem || "") }
      if (m.state !== before) root.refresh()
    }
  }
  Process {
    id: probe
    command: ["python3", "-I", root.manager, "status", "--json"]
    running: true
    stdout: StdioCollector {
      onStreamFinished: {
        let m
        try { m = JSON.parse(text) } catch (e) { return }
        if (!m || !Array.isArray(m.models) || !Array.isArray(m.sets)) return
        root.info = m
        root.job = m.job
      }
    }
  }
  Process {
    id: action
    onExited: code => {
      root.working = false
      if (code !== 0) failure.running = true
      root.refresh()
    }
  }
  // Omarchy's manual goes out of date when Omarchy is updated, after which the bar starts again.
  Timer { interval: 60000; running: true; onTriggered: refresher.running = true }
  Process { id: refresher; command: ["python3", "-I", root.manager, "refresh"] }
  property string checked: "" // "", checking, done or failed
  Process {
    id: checker
    command: ["python3", "-I", root.manager, "check"]
    onExited: code => { root.checked = code === 0 ? "done" : "failed"; root.refresh() }
  }
  Process { id: failure; command: ["omarchy-notification-send", strings.t("title"), strings.t("failed")] }

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    centerFigures: false
    text: root.downloading ? "󰇚" : "\u{EEF8}"
    dimmed: !root.running && !root.downloading
    tooltipText: strings.t("title") + " · " + (root.downloading ? root.progressText() : strings.t(root.running ? "state.on" : "state.off"))
    onPressed: function(mouseButton) { if (mouseButton === Qt.LeftButton) root.popupOpen = !root.popupOpen }
  }

  function progressText() {
    if (!job || job.total <= 0 || job.done <= 0) return strings.t("preparing")
    return strings.t("progress").arg(Math.floor(job.done * 100 / job.total)).arg(gigabytes(job.total))
  }
  function problemText() {
    if (!job || job.state !== "failed") return ""
    const key = "failed." + job.problem, text = strings.t(key)
    return text === key ? strings.t("failed") : text
  }

  component Words: Text {
    textFormat: Text.PlainText
    color: root.ink
    font.family: Style.font.family
    font.pixelSize: Style.font.body
  }
  component Faint: Words { opacity: 0.6; font.pixelSize: Style.font.bodySmall }
  component Act: Button {
    foreground: root.ink
    bordered: true
    fontSize: Style.font.body
    iconSize: Style.font.body
    enabled: !root.working
    opacity: enabled ? 1 : 0.5
  }
  // A line that leads somewhere else.
  component Leads: Item {
    id: leads
    property string text: ""
    property string mark: Commons.I18n.rightToLeft ? "‹" : "›"
    signal clicked()
    width: parent ? parent.width : 0
    height: Style.space(30)
    Words { anchors { left: parent.left; verticalCenter: parent.verticalCenter } text: leads.text; opacity: area.containsMouse ? 1 : 0.7 }
    Words { anchors { right: parent.right; verticalCenter: parent.verticalCenter } text: leads.mark; opacity: area.containsMouse ? 1 : 0.7 }
    MouseArea { id: area; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: leads.clicked() }
  }
  component Bar: Rectangle {
    height: Style.space(3)
    radius: height / 2
    color: Util.alpha(root.ink, 0.15)
    Rectangle {
      width: root.job && root.job.total > 0 ? parent.width * Math.min(1, root.job.done / root.job.total) : 0
      height: parent.height
      radius: parent.radius
      color: Commons.Color.accent
    }
  }

  // One line: what it is, a word about it, and whether it is here. More only under the pointer.
  component Entry: Item {
    id: entry
    required property var item
    property string about: ""
    property string details: about
    property bool removable: false
    property string label: entry.item.own ? entry.item.name : root.nameOf(entry.item.id)
    property bool opens: false     // a click shows more instead of downloading
    readonly property bool other: item.here && item.used === false // here, but another size is in use
    readonly property bool renews: item.here && !other && item.newer === true && item.fits !== false
    readonly property bool acts: opens || (renews ? !root.downloading : other ? !root.working : !item.here && !blocked)
    signal opened()
    readonly property bool coming: root.downloading && (root.job.id === item.id || root.job.step === item.id)
    readonly property bool asking: root.removing === item.id
    readonly property bool blocked: item.fits === false || root.downloading || root.info === null || (root.info.hardware !== "ready" && item.needs === undefined)
    property alias hot: over.hovered
    width: parent ? parent.width : 0
    height: Style.space(32)

    HoverHandler { id: over; cursorShape: entry.acts ? Qt.PointingHandCursor : Qt.ArrowCursor }
    TapHandler {
      enabled: entry.acts
      onTapped: if (entry.opens) entry.opened(); else if (entry.other) root.run(["use", entry.item.id]); else root.fetch(entry.item)
    }
    Rectangle {
      anchors { fill: parent; leftMargin: -Style.space(8); rightMargin: -Style.space(8) }
      radius: Style.cornerRadius
      color: over.hovered ? Style.hoverFill : "transparent"
    }
    Words {
      id: name
      anchors { left: parent.left; verticalCenter: parent.verticalCenter }
      width: Math.min(implicitWidth, entry.width * 0.6)
      elide: Text.ElideRight
      text: entry.label
    }
    Faint {
      anchors { left: parent.left; leftMargin: Math.max(Style.space(128), name.width + Style.space(12)); right: side.left; rightMargin: Style.space(8); verticalCenter: parent.verticalCenter }
      elide: Text.ElideRight
      text: over.hovered ? entry.details : entry.about
    }
    Row {
      id: side
      anchors { right: parent.right; verticalCenter: parent.verticalCenter }
      spacing: Style.space(8)
      Button {
        visible: entry.removable && entry.item.here && !root.downloading && (over.hovered || entry.asking)
        anchors.verticalCenter: parent.verticalCenter
        foreground: root.ink
        fontSize: Style.font.bodySmall
        iconSize: Style.font.bodySmall
        horizontalPadding: Style.space(6)
        verticalPadding: Style.space(2)
        text: entry.asking ? strings.t("sure") : ""
        iconText: "󰩺"
        tooltipText: strings.t("remove")
        active: entry.asking
        enabled: !root.working
        onClicked: {
          if (!entry.asking) { root.removing = entry.item.id; return }
          root.removing = ""
          root.run(["remove", entry.item.id])
        }
      }
      Faint {
        anchors.verticalCenter: parent.verticalCenter
        text: entry.renews && !entry.coming ? (entry.opens || !entry.item.used ? strings.t("update") : strings.t("updateSize").arg(root.size(entry.item.size))) : entry.other ? strings.t("use") : entry.item.here ? "✓" : entry.opens ? "" : entry.coming ? "" : entry.item.fits === false ? strings.t(entry.item.memory ? "tooBig" : "noSpace") : root.size(entry.item.size)
        color: entry.item.here && !entry.other && !entry.renews ? Commons.Color.accent : root.ink
        opacity: entry.renews || entry.item.here && !entry.other ? 1 : over.hovered && entry.acts ? 1 : 0.6
      }
      Words {
        visible: !entry.opens && !entry.item.here && entry.item.fits !== false
        anchors.verticalCenter: parent.verticalCenter
        text: "󰇚"
        opacity: entry.coming ? 1 : entry.blocked ? 0.25 : over.hovered ? 1 : 0.7
        color: entry.coming ? Commons.Color.accent : root.ink
      }
    }
  }

  PopupCard {
    id: popup
    anchorItem: root
    bar: root.bar
    owner: root
    open: root.popupOpen
    contentWidth: popup.fittedContentWidth(Style.space(360))
    contentHeight: popup.fittedContentHeight(content.wanted)

    Flickable {
      anchors.fill: parent
      contentHeight: content.wanted
      clip: true
      boundsBehavior: Flickable.StopAtBounds
      Content { id: content; width: parent.width }
    }
  }

  property alias view: content
  component Content: Column {
    id: body
    readonly property bool home: root.page === "home"
    // An open list is drawn inside the card, so there has to be room for it.
    readonly property real wanted: Math.max(implicitHeight, picker.popupOpen
      ? home1.y + picker.y + picker.height + Style.space(12) + picker.options.length * (picker.popupRowHeight + Style.spacing.labelGap) : 0)
    function openList() { picker.open() }
    function closeList() { picker.close() }
    spacing: Style.space(12)

    // --- every day ---
    Column {
      id: home1
      visible: body.home
      width: parent.width
      spacing: Style.space(12)

      Item {
        width: parent.width
        height: title.implicitHeight
        Words { id: title; text: strings.t("title"); font.pixelSize: Style.font.subtitle; font.bold: true }
        Faint {
          anchors { right: parent.right; baseline: title.baseline }
          visible: root.info !== null && !root.fresh
          text: root.info ? strings.t(root.running ? "state.on" : "state.off") + " · " + strings.t("freeMemory").arg(Commons.I18n.formatNumber(root.info.free, 1)) : ""
        }
      }

      Dropdown {
        id: picker
        visible: root.usable.length > 0
        width: parent.width
        showLabel: false
        options: root.usable.map(m => ({ value: m.id, label: root.nameOf(m.id) }))
        onChanged: name => root.run(["use", name])
        // Dropdown sets its own value when used, which would undo a plain binding.
        Binding on value { value: root.info ? root.info.model : "" }
      }
      Row {
        visible: root.usable.length > 0
        spacing: Style.space(8)
        Act {
          text: strings.t("askNow")
          onClicked: { root.close(); Quickshell.execDetached(["omarchy-shell", "shell", "toggle", "blackalice.tinydragon"]) }
        }
        Act { text: strings.t("chat"); onClicked: { root.run(["chat"]); root.close() } }
        Act { visible: root.running && root.info.managed; text: strings.t("stop.server"); onClicked: root.run(["stop"]) }
      }

      // The first time: one button.
      Words {
        width: parent.width
        wrapMode: Text.Wrap
        visible: root.fresh && !root.downloading
        text: root.info === null ? "" : strings.t(root.info.hardware === "ready" ? "welcome" : "npu." + root.info.hardware)
        opacity: 0.8
      }
      Act {
        visible: root.fresh && !root.downloading && ["ready", "driver"].includes(root.info.hardware)
        width: parent.width
        text: root.info === null ? "" : root.info.hardware === "driver" ? strings.t("driverGet") : strings.t("setUp").arg(root.size(root.info.setup.size))
        onClicked: root.info.hardware === "driver" ? root.inTerminal("omarchy-pkg-add fastrpc") : root.fetch(root.info.setup)
      }
      Faint {
        width: parent.width
        wrapMode: Text.Wrap
        visible: root.fresh && !root.downloading && root.info.hardware === "ready"
        text: root.info ? root.info.setup.steps.map(root.nameOf).join(", ") : ""
      }
    }

    // A download is shown on every page.
    Column {
      visible: root.downloading
      width: parent.width
      spacing: Style.space(6)
      Item {
        width: parent.width
        height: getting.implicitHeight
        Faint {
          id: getting
          anchors { left: parent.left; right: stopGetting.left; rightMargin: Style.space(8) }
          elide: Text.ElideRight
          opacity: 0.8
          text: root.job ? (root.nameOf(root.job.step || (root.job.id === "setup" ? "" : root.job.id)) + "  " + root.progressText()).trim() : ""
        }
        Faint {
          id: stopGetting
          anchors.right: parent.right
          text: strings.t("cancel")
          opacity: stopArea.containsMouse ? 1 : 0.6
          MouseArea { id: stopArea; anchors { fill: parent; margins: -Style.space(6) } hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: root.run(["cancel"]) }
        }
      }
      Bar { width: parent.width }
    }
    Faint {
      width: parent.width
      wrapMode: Text.Wrap
      visible: text !== ""
      color: Commons.Color.urgent
      opacity: 1
      text: root.problemText()
    }

    Column {
      visible: body.home && root.info !== null
      width: parent.width
      spacing: Style.space(4)
      Rectangle { width: parent.width; height: 1; color: root.ink; opacity: 0.12 }
      Leads {
        visible: !root.fresh && !root.downloading && root.info !== null && root.info.hardware === "ready" && root.info.reranker.state === "missing" && !root.info.reranker.own && root.info.reranker.fits
        text: strings.t("addSearch")
        mark: root.info ? root.size(root.info.reranker.size) + "  󰇚" : ""
        onClicked: root.fetch(root.info.reranker)
      }
      Leads {
        visible: !root.fresh && root.info !== null && root.info.hotkey === false
        text: strings.t(root.copied ? "hotkeyCopied" : "hotkey")
        mark: root.copied ? "✓" : "󰆏"
        onClicked: { Quickshell.execDetached(["wl-copy", root.hotkey]); root.copied = true }
      }
      Faint {
        width: parent.width
        wrapMode: Text.Wrap
        visible: root.copied
        text: strings.t("hotkeyWhere")
      }
      Leads { text: strings.t(root.fresh ? "chooseMyself" : "modelsAndData"); onClicked: root.show("models") }
    }

    // --- models and data ---
    Row {
      visible: !body.home
      spacing: Style.space(14)
      Repeater {
        model: [["home", Commons.I18n.rightToLeft ? "›" : "‹"], ["models", strings.t("models")], ["sets", strings.t("sets")]]
        Words {
          id: tab
          required property var modelData
          text: modelData[1]
          font.pixelSize: Style.font.subtitle
          font.bold: root.page === modelData[0]
          opacity: root.page === modelData[0] || tabArea.containsMouse ? 1 : 0.5
          MouseArea { id: tabArea; anchors { fill: parent; margins: -Style.space(6) } hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: root.show(tab.modelData[0]) }
        }
      }
    }
    Column {
      visible: root.page === "models"
      width: parent.width
      Repeater {
        model: root.models.filter(m => m.size > 0)
        Entry {
          required property var modelData
          item: modelData
          removable: true
          about: strings.t(modelData.about)
          details: strings.t("needs").arg(Commons.I18n.formatNumber(modelData.memory, 1))
        }
      }
      Entry {
        visible: root.info !== null && (item.here || !item.own)
        item: root.info ? root.info.reranker : ({ id: "", here: false, size: 0 })
        label: strings.t("betterSearch")
        about: strings.t("findsMore")
        details: strings.t("needs").arg(Commons.I18n.formatNumber(item.memory || 0, 1))
        removable: item.own === false
      }
    }
    Column {
      visible: root.page === "sets"
      width: parent.width
      Repeater {
        model: root.info ? root.info.sets.concat(root.info.own.slice(0, 12).map(n => ({ id: "own:" + n, name: n, size: 0, here: true, own: true }))) : []
        Column {
          id: one
          required property var modelData
          readonly property bool wiki: modelData.id === "wikipedia"
          readonly property var used: wiki ? root.info.wikipedias.find(w => w.used) : undefined
          width: parent.width
          Entry {
            item: one.modelData
            opens: one.wiki
            onOpened: root.sizes = !root.sizes
            about: one.wiki ? strings.t(one.used ? "size." + one.used.id : root.sizes ? "" : "chooseSize") : strings.t(one.modelData.own ? "yours" : "about." + one.modelData.id)
            details: one.wiki ? strings.t("chooseSize") : one.modelData.id === "arch" && one.modelData.here ? strings.t("withSystem") : about
          }
          Column {
            visible: one.wiki && root.sizes
            x: Style.space(16)
            width: parent.width - x
            Repeater {
              model: one.wiki ? root.info.wikipedias : []
              Entry {
                required property var modelData
                item: modelData
                label: strings.t("size." + modelData.id)
                removable: modelData.removable
                about: modelData.month ? new Date(modelData.month + "-15").toLocaleDateString(Qt.locale(Commons.I18n.formatLocale), "MMM yyyy") : ""
              }
            }
          }
        }
      }
    }
    Column {
      visible: root.page === "sets"
      width: parent.width
      spacing: Style.space(4)
      Rectangle { width: parent.width; height: 1; color: root.ink; opacity: 0.12 }
      Leads {
        text: strings.t(root.checked === "" ? "check" : root.checked === "checking" ? "checking" : root.checked === "failed" ? "checkFailed"
          : root.info && root.info.sets.some(s => s.newer) ? "updateFound" : "upToDate")
        mark: root.checked === "done" ? "✓" : "󰑐"
        onClicked: if (!checker.running) { root.checked = "checking"; checker.running = true }
      }
      Leads { text: strings.t("addFolder"); mark: "󰝰"; onClicked: { Quickshell.execDetached(["python3", "-I", root.manager, "folder"]); root.close() } }
    }
  }
}
