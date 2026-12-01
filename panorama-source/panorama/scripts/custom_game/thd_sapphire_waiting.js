(function () {
    var panel = $("#SapphireWaiting");
    var list = $("#SapphireWaitingRows");
    var count = $("#SapphireWaitingCount");
    if (!panel || !list || !count) return;

    var rows = {};

    function update(snapshot) {
        var members = snapshot && snapshot.members;
        var ids = members ? Object.keys(members).sort(function (a, b) { return Number(a) - Number(b); }) : [];
        panel.SetHasClass("HasRoster", ids.length > 0);
        if (!ids.length) return;

        var connected = 0;
        ids.forEach(function (id) {
            var member = members[id];
            var row = rows[id];
            if (!row) {
                var root = $.CreatePanel("Panel", list, "");
                root.AddClass("SapphireWaitingRow");
                var name = $.CreatePanel("Label", root, "");
                name.AddClass("SapphireWaitingName");
                var state = $.CreatePanel("Label", root, "");
                state.AddClass("SapphireWaitingState");
                row = rows[id] = { root: root, name: name, state: state };
            }

            var ready = Number(member.connected) === 1;
            if (ready) connected++;
            row.name.text = String(member.name || "玩家");
            row.root.SetHasClass("IsConnected", ready);
            row.state.text = ready ? "已就绪" : "未就绪";
        });

        Object.keys(rows).forEach(function (id) {
            if (Object.prototype.hasOwnProperty.call(members, id)) return;
            rows[id].root.DeleteAsync(0);
            delete rows[id];
        });
        count.text = connected + " / " + ids.length;
    }

    CustomNetTables.SubscribeNetTableListener("react_table", function (_, key, snapshot) {
        if (key === "sapphire_waiting") update(snapshot);
    });
    update(CustomNetTables.GetTableValue("react_table", "sapphire_waiting"));
})();
