/* Read-only Rime lookup worker. Build with librime >= 1.10.
 * stdin is bounded ASCII pinyin, stdout one tab-separated candidate list.
 * No input on the command line, no desktop/Wayland process or IPC service. */
#include <rime_api.h>
#include <stdio.h>
#include <string.h>

static int lookup(RimeApi *api, RimeSessionId session, const char *raw)
{
    RimeClearComposition(session);
    if (!RimeSetInput(session, raw)) return 0;
    for (size_t i = 0; i < 24; ++i) {
        /* Index zero is already highlighted. The API reports no change. */
        if (i && !api->highlight_candidate(session, i)) break;
        RIME_STRUCT(RimeContext, ctx);
        if (!RimeGetContext(session, &ctx)) break;
        int n = ctx.menu.highlighted_candidate_index;
        /* The touchscreen commits a whole string. Do not offer prefix-only
         * matches that would silently discard unconverted syllables. */
        int full = n >= 0 && n < ctx.menu.num_candidates &&
                   ctx.composition.sel_start == 0 &&
                   ctx.composition.sel_end == ctx.composition.length;
        if (full) {
            const char *word = ctx.menu.candidates[n].text;
            if (word && *word && strlen(word) <= 128 && !strpbrk(word, "\t\r\n"))
                printf("%s\t", word);
        }
        RimeFreeContext(&ctx);
        if (!full) break;
    }
    return 1;
}

int main(int argc, char **argv)
{
    if (argc != 2) return 2;
    RimeApi *api = rime_get_api();
    if (!RIME_API_AVAILABLE(api, highlight_candidate)) return 3;
    RIME_STRUCT(RimeTraits, t);
    t.app_name = "rime.slint";
    t.shared_data_dir = "/usr/share/rime-data";
    t.user_data_dir = argv[1]; /* Per-worker private tmpfs, never a user profile. */
    t.min_log_level = 3;
    t.log_dir = "";
    RimeSetup(&t);
    RimeInitialize(&t);
    RimeSessionId session = RimeCreateSession();
    if (!session || !RimeSelectSchema(session, "luna_pinyin_simp")) return 4;
    RimeSetOption(session, "zh_simp", True);
    RimeSetOption(session, "incognito", True);
    char raw[36];
    while (fgets(raw, sizeof raw, stdin)) {
        size_t n = strcspn(raw, "\n");
        if (!n || n > 32 || raw[n] != '\n' ||
            strspn(raw, "abcdefghijklmnopqrstuvwxyz'") != n) break;
        raw[n] = 0;
        if (!lookup(api, session, raw)) break;
        putchar('\n');
        if (fflush(stdout)) break;
    }
    RimeDestroySession(session);
    RimeFinalize();
    return 0;
}
