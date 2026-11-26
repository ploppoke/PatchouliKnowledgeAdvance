#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <mgba/flags.h>
#include <mgba/core/core.h>
#include <mgba/core/log.h>
#include <mgba/core/serialize.h>
#include <mgba-util/vfs.h>

struct Read {
    uint32_t addr, length;
};

struct Run {
    struct mCore *core;
    const char *prefix;
    uint32_t frame, limit, interval;
    struct Read reads[32];
    size_t read_count;
};

static void log_line(struct mLogger *logger, int category, enum mLogLevel level,
                     const char *format, va_list args)
{
    (void)logger;
    if (level > mLOG_WARN)
        return;
    const char *name = mLogCategoryName(category);
    fprintf(stderr, "mgba %s: ", name ? name : "?");
    vfprintf(stderr, format, args);
    fputc('\n', stderr);
}

static bool u32(const char *text, uint32_t *out)
{
    text += strspn(text, " \t\r");
    if (*text < '0' || *text > '9')
        return false;
    errno = 0;
    char *end;
    unsigned long value = strtoul(text, &end, strncmp(text, "0x", 2) && strncmp(text, "0X", 2) ? 10 : 16);
    if (errno || end[strspn(end, " \t\r")] || value > UINT32_MAX)
        return false;
    *out = (uint32_t)value;
    return true;
}

static bool parse_reads(struct Run *run, char *spec)
{
    char *next;
    for (char *token = strtok_r(spec, ",", &next); token; token = strtok_r(NULL, ",", &next)) {
        char *colon = strchr(token, ':');
        if (!colon || run->read_count == sizeof(run->reads) / sizeof(run->reads[0]))
            return false;
        *colon = 0;
        struct Read *req = &run->reads[run->read_count];
        if (!u32(token, &req->addr) || !u32(colon + 1, &req->length) || !req->length ||
            req->length - 1 > UINT32_MAX - req->addr)
            return false;
        ++run->read_count;
    }
    return run->read_count > 0;
}

static char *load_keys(const char *spec)
{
    FILE *file = fopen(spec, "rb");
    if (!file)
        return errno == ENOENT && strchr(spec, ',') ? strdup(spec) : NULL;
    char *data = NULL;
    if (fseek(file, 0, SEEK_END) == 0) {
        long size = ftell(file);
        if (size >= 0 && fseek(file, 0, SEEK_SET) == 0) {
            data = malloc((size_t)size + 1);
            if (data && fread(data, 1, (size_t)size, file) == (size_t)size) {
                data[size] = 0;
            } else {
                free(data);
                data = NULL;
            }
        }
    }
    fclose(file);
    return data;
}

static bool write_image(struct mCore *core, const char *path, bool state)
{
    struct VFile *file = VFileOpen(path, O_WRONLY | O_CREAT | O_EXCL);
    if (!file) {
        perror(path);
        return false;
    }
    bool ok = state ? mCoreSaveStateNamed(core, file, SAVESTATE_ALL) : mCoreTakeScreenshotVF(core, file);
    if (!(file->close(file) && ok)) {
        fprintf(stderr, "cannot write %s\n", path);
        return false;
    }
    return true;
}

static bool shot(struct Run *run, const char *label)
{
    char path[4096];
    int size = label ? snprintf(path, sizeof(path), "%s.%s.png", run->prefix, label)
                     : snprintf(path, sizeof(path), "%s.f%05" PRIu32 ".png", run->prefix, run->frame);
    if (size < 0 || (size_t)size >= sizeof(path)) {
        fprintf(stderr, "capture path too long\n");
        return false;
    }
    if (!write_image(run->core, path, false))
        return false;
    if (label)
        printf("LABEL %s frame=%" PRIu32 " %s\n", label, run->frame, path);
    else
        printf("SHOT %" PRIu32 " %s\n", run->frame, path);
    return true;
}

static void dump_reads(const struct Run *run)
{
    for (size_t i = 0; i < run->read_count; ++i) {
        struct Read req = run->reads[i];
        printf("READ 0x%08" PRIX32 " len=%" PRIu32 ":", req.addr, req.length);
        for (uint32_t j = 0; j < req.length; ++j)
            printf(" %02X", (unsigned)run->core->rawRead8(run->core, req.addr + j, -1));
        putchar('\n');
    }
}

static bool step(struct Run *run, uint32_t mask, uint32_t frames)
{
    run->core->setKeys(run->core, mask);
    while (frames-- && run->frame < run->limit) {
        run->core->runFrame(run->core);
        ++run->frame;
        if (run->interval && run->frame % run->interval == 0 && !shot(run, NULL))
            return false;
    }
    return true;
}

static int play(struct Run *run, char *keys)
{
    char *next;
    for (char *line = strtok_r(keys, ";\n", &next); line; line = strtok_r(NULL, ";\n", &next)) {
        line += strspn(line, " \t\r");
        line[strcspn(line, "\r")] = 0;
        if (!*line || *line == '#')
            continue;
        char *frames = strchr(line, ',');
        if (!frames)
            return 2;
        *frames++ = 0;
        char *label = strchr(frames, ',');
        if (label) {
            *label++ = 0;
            if (!*label || label[strspn(label, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")])
                return 2;
        }
        uint32_t mask, duration;
        if (!u32(line, &mask) || mask > 0x3FF || !u32(frames, &duration) || !duration)
            return 2;
        if (run->frame == run->limit)
            break;
        uint32_t start = run->frame;
        if (!step(run, mask, duration))
            return 1;
        if (label && run->frame - start == duration) {
            if (!shot(run, label))
                return 1;
            dump_reads(run);
        }
    }
    return 0;
}

static int usage(const char *name)
{
    fprintf(stderr, "usage: %s ROM OUTPREFIX [--sram FILE] [--state FILE] [--keys SPEC]\n"
                    "       [--shot-every N] [--read ADDR:LEN[,ADDR:LEN]] [--save-state FILE] [--max-frames N]\n", name);
    return 2;
}

int main(int argc, char **argv)
{
    if (argc < 3 || !(argc & 1))
        return usage(argv[0]);
    const char *rom = argv[1], *sram = NULL, *state = NULL, *save_state = NULL, *spec = NULL;
    struct Run run = {.prefix = argv[2], .limit = UINT32_MAX};
    for (int i = 3; i < argc; i += 2) {
        const char *flag = argv[i];
        char *value = argv[i + 1];
        if (!strcmp(flag, "--sram"))
            sram = value;
        else if (!strcmp(flag, "--state"))
            state = value;
        else if (!strcmp(flag, "--save-state"))
            save_state = value;
        else if (!strcmp(flag, "--keys"))
            spec = value;
        else if (!strcmp(flag, "--shot-every") && u32(value, &run.interval) && run.interval)
            continue;
        else if (!strcmp(flag, "--max-frames") && u32(value, &run.limit) && run.limit)
            continue;
        else if (!strcmp(flag, "--read") && parse_reads(&run, value))
            continue;
        else
            return usage(argv[0]);
    }
    char *keys = spec ? load_keys(spec) : NULL;
    if (spec && !keys) {
        fprintf(stderr, "cannot read timeline %s\n", spec);
        return 2;
    }
    setvbuf(stdout, NULL, _IOLBF, 0);
    struct mLogFilter filter;
    mLogFilterInit(&filter);
    filter.defaultLevels = mLOG_FATAL | mLOG_ERROR | mLOG_WARN;
    struct mLogger logger = {.log = log_line, .filter = &filter};
    mLogSetDefaultLogger(&logger);

    int status = 1;
    color_t *pixels = NULL;
    struct mCore *core = mCoreFind(rom);
    if (!core || !core->init(core)) {
        fprintf(stderr, "cannot initialize core for %s\n", rom);
        free(core);
        goto finish;
    }
    run.core = core;
    mCoreInitConfig(core, "boots.shot");
    core->opts.useBios = false;
    core->opts.skipBios = true;
    if (!mCoreLoadFile(core, rom)) {
        fprintf(stderr, "cannot load ROM %s\n", rom);
        goto deinit;
    }
    // The temporary save overlay prevents changes to the supplied SRAM file.
    if (sram && !mCoreLoadSaveFile(core, sram, true)) {
        fprintf(stderr, "cannot load SRAM %s\n", sram);
        goto deinit;
    }
    unsigned width, height;
    core->desiredVideoDimensions(core, &width, &height);
    pixels = calloc((size_t)width * height, sizeof(*pixels));
    if (!pixels) {
        perror("video buffer");
        goto deinit;
    }
    core->setVideoBuffer(core, pixels, width);
    core->reset(core);
    if (state) {
        struct VFile *file = VFileOpen(state, O_RDONLY);
        bool loaded = file && mCoreLoadStateNamed(core, file, SAVESTATE_ALL);
        if (file)
            file->close(file);
        if (!loaded) {
            fprintf(stderr, "cannot load savestate %s\n", state);
            goto deinit;
        }
    }
    printf("ROM %s %ux%u%s%s\n", rom, width, height, sram ? " sram" : "", state ? " state" : "");
    if (keys) {
        status = play(&run, keys);
        if (status == 2)
            fprintf(stderr, "bad timeline: expected mask,frames[,label]\n");
    } else {
        status = step(&run, 0, run.limit == UINT32_MAX ? 4500 : run.limit) ? 0 : 1;
    }
    if (!status) {
        if (save_state && !write_image(core, save_state, true))
            status = 1;
        dump_reads(&run);
        printf("DONE frames=%" PRIu32 "\n", run.frame);
    }

deinit:
    mCoreConfigDeinit(&core->config);
    core->deinit(core);
finish:
    free(pixels);
    free(keys);
    mLogSetDefaultLogger(NULL);
    mLogFilterDeinit(&filter);
    return status;
}
