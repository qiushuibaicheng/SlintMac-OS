"""Overview summaries built from public UI fields. No screen capture or pixel copies."""

def summary(ui, tab, section=0):
    if tab == 0:
        return f"CPU  {round(ui.cpu_pct*100)}%     内存  {round(ui.mem_pct*100)}%", None
    if tab == 1:
        # Never show a private result, the signed-in feed or the search query.
        if ui.bili_mode == 0 and not (ui.bili_search_open or ui.bili_login_open or ui.bili_loading):
            card = ui.b0
            if card.has_cover:
                return "综合热门", card.cover
        return "哔哩哔哩", None
    if tab == 8:
        if not (ui.dy_input or ui.dy_favs or ui.dy_loading):
            model = ui.dy_list
            if model and model.row_count() > 0:
                card = model.row_data(0)
                if card.has_cover:
                    return "推荐", card.cover
        return "抖音", None
    if tab == 4:
        return ("无线网络","声音与蓝牙","外观与主题","关于本机")[section % 4], None
    if tab == 7:
        return "海岸" if ui.wall_style == 1 else ("已暂停" if ui.video_paused else "动态壁纸"), None
    if tab == 2:
        return ui.focus_text or "专注时钟", None
    return {9:"LinkPad   ·   远程控制", 3:"音乐播放器", 5:"内置应用", 6:"文件传输"}.get(tab,""), None

