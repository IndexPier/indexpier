// Included after the shared analyzer, scoring and top-k helpers in _native.cpp.
// IPR1 is little-endian. Offsets are absolute. All sections are in one file:
// header | hash table | length scales | word pairs | postings | optional folder catalog.
namespace mapped {
constexpr Id header = 32, record = 32, block = 64, threshold = 32;
constexpr Id packed = 1, cjk = 2, wide_pairs = 4, uniform = 8;
constexpr Id length_mask = (Id{1} << 29) - 1;

static void check(bool ok) {
    if (!ok) throw std::invalid_argument("invalid mapped snapshot");
}

static Id offset(uint64_t value) {
    if (value > UINT32_MAX)
        throw std::invalid_argument("mapped snapshots must be smaller than 4 GiB, use sqlite");
    return static_cast<Id>(value);
}

// Key and posting lengths vary. Even a 32-bit value can be unaligned.
template<class T> T read(const char *p) {
    T value;
    std::memcpy(&value, p, sizeof(value));
    return value;
}

static Id bucket(std::string_view name, Id mask) {
    Id h = 2166136261U;
    for (unsigned char c : name) h = (h ^ c) * 16777619U;
    return (h ^ (h >> 16)) & mask;
}

// Stream to the caller's private file. Keep one term's scratch space, not a
// second complete copy of the index. Only the header and slot table need a seek.
class Output {
    PyObject *file;
    std::vector<char> buffer;
    Id written = 0;
public:
    explicit Output(PyObject *file) : file(file) { buffer.reserve(131072); }
    Id position() const { return offset(written + uint64_t(buffer.size())); }
    void flush() {
        if (buffer.empty()) return;
        const auto size = static_cast<Py_ssize_t>(buffer.size());
        Owned sent(PyObject_CallMethod(file, "write", "y#", buffer.data(), size), Py_DecRef);
        if (!sent) throw PythonError{};
        if (PyLong_AsSsize_t(sent.get()) != size) {
            if (!PyErr_Occurred()) PyErr_SetString(PyExc_OSError, "short snapshot write");
            throw PythonError{};
        }
        written = position();
        buffer.clear();
    }
    void seek(Id at) {
        flush();
        Owned result(PyObject_CallMethod(file, "seek", "I", at), Py_DecRef);
        if (!result) throw PythonError{};
        written = at;
    }
    void bytes(const void *data, size_t n) {
        auto p = static_cast<const char *>(data);
        while (n) {
            const auto count = std::min(n, buffer.capacity() - buffer.size());
            buffer.insert(buffer.end(), p, p + count);
            if (buffer.size() == buffer.capacity()) flush();
            p += count;
            n -= count;
        }
    }
    template<class T> void put(T x) { bytes(&x, sizeof(x)); }
};

// Each adjacent-word key is (right ordinal * document slots + document ID).
// For a sorted block, subtract the first key and position. The remaining
// integers are nondecreasing. Encode their low bits as a packed array and
// their upper bits as positions in a short bit vector (partitioned Elias-Fano).
template<class Key>
static void write_pairs(Output &out, const uint64_t *rows, Id count, Id n, bool compress) {
    auto at = [&](Id i) {
        return Key((rows[i] >> 32) * n + Id(rows[i]));
    };
    if (!compress || count < threshold) {
        for (Id i = 0; i < count; ++i) out.put(at(i));
        return;
    }
    // Compute directory offsets from the first and last values of each block.
    // Recompute those bounds on the second pass to avoid buffering the list.
    const auto blocks = (count + uint64_t(block) - 1) / block;
    uint64_t start = blocks * (sizeof(Key) + sizeof(Id));
    for (int pass = 0; pass < 2; ++pass) {
        for (uint64_t i = 0; i < count; i += block) {
            const Id len = std::min<uint64_t>(block, count - i);
            const Key base = at(i);
            const uint64_t span = at(i + len - 1) - base - (len - 1);
            const uint64_t mean = span / len;
            const unsigned width = mean ? 63 - __builtin_clzll(mean) : 0;
            const auto low_bytes = (width * len + 7) / 8;
            const auto high_bytes = ((span >> width) + len + 7) / 8;
            check(high_bytes <= 24);
            if (!pass) {
                out.put(base);
                out.put(offset(start));
                start += 1 + low_bytes + high_bytes;
                continue;
            }
            // At most 63 low bits and three high bits per value.
            unsigned char bits[8 * block + 3 * block / 8]{};
            const uint64_t mask = (uint64_t{1} << width) - 1;
            for (Id j = 0; j < len; ++j) {
                const uint64_t value = at(i + j) - base - j;
                const auto high = (value >> width) + j;
                check(high / 8 < high_bytes);
                bits[low_bytes + high / 8] |= 1u << (high % 8);
                uint64_t low = value & mask;
                unsigned bit = j * width;
                while (low) {
                    bits[bit / 8] |= static_cast<unsigned char>(low << (bit % 8));
                    low >>= 8 - bit % 8;
                    bit += 8 - bit % 8;
                }
            }
            out.put(static_cast<unsigned char>(width));
            out.bytes(bits, low_bytes + high_bytes);
        }
    }
}

struct Entry {
    const Term *term;
    Id start = 0;
};

// Sparse lists store gaps for singleton matches and a column of IDs and
// scores for repeated matches. A dense list has one FP32 value per slot.
template<class Doc>
static void write_term(const Index &idx, Output &out, const Entry &entry, double avg) {
    const auto &t = *entry.term;
    const auto df = t.rows.size(), n = idx.lengths.size();
    const Weights weights(t.type, idx.live, df);
    const bool dense = df * 3 >= n * 2;
    std::vector<uint8_t> gaps;
    std::vector<Doc> ids;
    std::vector<float> scores(dense ? n : 0);
    Id next = 0;
    for (size_t j = 0; j < df; ++j) {
        const auto row = t.rows.begin()[j];
        const Id doc = t.wide ? row : row >> 8;
        const Id freq = t.wide ? (*t.wide)[j] : row & 255;
        if (freq == 1 && !dense) {
            const auto gap = doc - next;
            gaps.push_back(static_cast<uint8_t>(std::min<Id>(255, gap)));
            if (gap >= 255) {
                for (unsigned b = 0; b < sizeof(Doc); ++b)
                    gaps.push_back(static_cast<uint8_t>(doc >> (8 * b)));
            }
            next = doc + 1;
        } else {
            const auto score = weights.score(freq, idx.lengths[doc], avg);
            if (dense) {
                scores[doc] = score;
            } else {
                ids.push_back(static_cast<Doc>(doc));
                scores.push_back(score);
            }
        }
    }
    if (t.name->size() > length_mask)
        throw std::invalid_argument("mapped snapshot key too long, use sqlite");
    // Fixed-width records such as log messages can have the same posting
    // score in every document. Compare the actual rounded scores.
    const bool constant = dense && df == n &&
        std::all_of(scores.begin(), scores.end(), [&](float x) { return x == scores.front(); });
    const Id family = constant ? 4 : dense ? 3 : weights.family;
    out.put(Id(t.name->size()) | (family << 29));
    out.put(t.type == Kind::Word ? t.ordinal + 1 : 0);
    out.put(Id(df - ids.size()));
    out.put(Id(ids.size()));
    out.put(entry.start);
    out.put(offset(t.pairs.size()));
    out.put(t.type == Kind::Word ? weights.idf : weights.weight);
    out.bytes(t.name->data(), t.name->size());
    out.bytes(gaps.data(), gaps.size());
    out.bytes(ids.data(), ids.size() * sizeof(Doc));
    out.bytes(scores.data(), (constant ? 1 : scores.size()) * sizeof(float));
}

static void encode(const Index &idx, Output &out, Id flags) {
    const auto n = offset(idx.lengths.size());
    const double avg = idx.total ? static_cast<double>(idx.total) / idx.live : 1.;
    Id slots = 1;
    while (slots <= 2ULL * idx.terms.size()) slots = offset(2ULL * slots);
    const Id table_end = offset(header + 4ULL * slots);
    if (idx.total && std::all_of(idx.lengths.begin(), idx.lengths.end(),
            [avg](Id x) { return x == missing || x == avg; })) flags |= uniform;
    offset(table_end + 24ULL * (flags & uniform ? 1 : n));
    std::vector<Id> table(slots);
    std::vector<Entry> entries;
    entries.reserve(idx.terms.size());
    for (auto &item : idx.terms) entries.push_back({&item.second});
    std::sort(entries.begin(), entries.end(), [](const auto &a, const auto &b) {
        const auto x = a.term->rows.size(), y = b.term->rows.size();
        return x != y ? x > y : a.term->ordinal < b.term->ordinal;
    });
    out.seek(table_end);
    for (auto norm : norms) {
        if (flags & uniform) out.put(norm.scale(1, Id(avg), avg));
        else for (Id length : idx.lengths)
            out.put(length == missing ? 0. : norm.scale(1, length, avg));
    }
    if (uint64_t(idx.next_term) * n > (uint64_t{1} << 32)) flags |= wide_pairs;
    std::vector<uint64_t> expanded;
    for (auto &entry : entries) {
        const auto &pairs = entry.term->pairs;
        entry.start = out.position();
        if (pairs.empty()) continue;
        const auto *rows = pairs.export_keys(expanded);
        const Id count = offset(pairs.size());
        if (flags & wide_pairs) write_pairs<uint64_t>(out, rows, count, n, flags & packed);
        else write_pairs<Id>(out, rows, count, n, flags & packed);
    }
    const Id terms = out.position();
    for (const auto &entry : entries) {
        auto pos = bucket(*entry.term->name, slots - 1);
        while (table[pos]) pos = (pos + 1) & (slots - 1);
        table[pos] = out.position();
        if (n <= 65536) write_term<uint16_t>(idx, out, entry, avg);
        else write_term<Id>(idx, out, entry, avg);
    }
    const Id end = out.position();
    out.seek(0);
    out.bytes("IPR1", 4);
    for (Id field : {flags, slots, n, idx.live, terms, end, end}) out.put(field);
    out.bytes(table.data(), table.size() * sizeof(Id));
    out.seek(end);
}

static PyObject *write(PyObject *, PyObject *args) {
    PyObject *obj, *file;
    int compress, use_cjk;
    if (!PyArg_ParseTuple(args, "OOpp:write_mapped", &obj, &file, &compress, &use_cjk))
        return nullptr;
    auto idx = get(obj);
    if (!idx) return nullptr;
    CallbackScope guard(*idx, nullptr);
    try {
        if (idx->loading) throw std::invalid_argument("unfinished index");
        Output out(file);
        encode(*idx, out, (compress ? packed : 0) | (use_cjk ? cjk : 0));
        Py_RETURN_NONE;
    } catch (const PythonError &) {
        return nullptr;
    } catch (const std::bad_alloc &) {
        return PyErr_NoMemory();
    } catch (const std::exception &e) {
        PyErr_SetString(PyExc_ValueError, e.what());
        return nullptr;
    }
}

struct Layout {
    const char *data;
    Id flags, slots, n, live, pairs, terms, end;

    explicit Layout(const Py_buffer &buffer) : data(static_cast<const char *>(buffer.buf)) {
        check(buffer.len >= header && !std::memcmp(data, "IPR1", 4));
        flags = read<Id>(data + 4);
        slots = read<Id>(data + 8);
        n = read<Id>(data + 12);
        live = read<Id>(data + 16);
        terms = read<Id>(data + 20);
        end = read<Id>(data + 24);
        const auto size = read<Id>(data + 28);
        const auto start = header + 4ULL * slots + 24ULL * (flags & uniform ? 1 : n);
        check(!(flags & ~(packed | cjk | wide_pairs | uniform)) && slots && !(slots & (slots - 1)) &&
              live <= n && start <= terms && terms <= end && end <= size && size == buffer.len);
        pairs = Id(start);
    }
};

struct Posting {
    Id position, family, word, singles, other, start, count;
    double idf;
    const char *rows;
};

// One scratch buffer per reader. Sparse queries clear only the previous
// candidates. A dense query leaves an explicit full reset for the next call.
struct Scratch {
    std::vector<double> scores;
    std::vector<Id> touched;
    bool sparse = true;

    void reset(Id n) {
        if (!sparse || scores.size() != n) scores.assign(n, 0.);
        else for (auto id : touched) scores[id] = 0.;
        touched.clear();
        sparse = true;
    }
    void add(Id doc, double value) {
        if (sparse && scores[doc] == 0.) touched.push_back(doc);
        scores[doc] += value;
    }
};
constexpr char scratch_name[] = "indexpier._native.MappedScratch";
static void free_scratch(PyObject *obj) {
    delete static_cast<Scratch *>(PyCapsule_GetPointer(obj, scratch_name));
}

struct Search : Layout {
    Scratch &scratch;
    Search(const Py_buffer &buffer, Scratch &scratch) : Layout(buffer), scratch(scratch) {}
    std::unordered_set<Id> seen;
    std::unordered_set<uint64_t> done;
    struct Bonus {
        Posting left;
        Id right;
        double value;
    };
    std::vector<Bonus> bonus;
    Posting previous{};

    Posting find(std::string_view name) const {
        Id pos = bucket(name, slots - 1);
        for (Id probes = 0; probes < slots; ++probes, pos = (pos + 1) & (slots - 1)) {
            const auto at = read<Id>(data + header + 4ULL * pos);
            if (!at) return {};
            check(at >= terms && uint64_t(at) + record <= end);
            const auto p = data + at;
            const auto first = read<Id>(p);
            const auto length = first & length_mask;
            check(length && uint64_t(at) + record + length <= end);
            if (length != name.size() || std::memcmp(name.data(), p + record, length)) continue;
            Posting t{at, first >> 29, read<Id>(p + 4), read<Id>(p + 8), read<Id>(p + 12),
                      read<Id>(p + 16), read<Id>(p + 20), read<double>(p + 24), p + record + length};
            const auto df = uint64_t(t.singles) + t.other;
            const auto need = t.family == 4 ? 4 : t.family == 3 ? 4ULL * n : t.singles;
            check(t.family <= 4 && (t.family != 4 || df == n) &&
                  df && df <= live && t.start >= pairs && t.start <= terms &&
                  std::isfinite(t.idf) && t.idf > 0 && t.idf <= 100 &&
                  uint64_t(at) + record + length + need <= end);
            return t;
        }
        throw std::invalid_argument("invalid mapped snapshot hash table");
    }
    Posting word(std::string_view name, bool) const { return find(name); }
    Posting character(Py_UCS4 a, Py_UCS4 b, bool) const {
        const uint64_t code = key(a, b) << 8;
        return find({reinterpret_cast<const char *>(&code), sizeof(code)});
    }

    template<class Doc> void sparse(const Posting &t) {
        const bool constant = flags & uniform;
        const auto scales = data + header + 4ULL * slots + 8ULL * (constant ? 1 : n) * t.family;
        const auto weight = t.family ? t.idf : std::pow(t.idf, 1.25);
        const auto scale = constant ? read<double>(scales) : 0.;
        if (constant) check(scale > 0 && scale < 4);
        const auto single = float(weight * scale);
        const char *p = t.rows;
        const char *stop = data + end;
        Id next = 0;
        for (Id i = 0; i < t.singles; ++i) {
            check(p < stop);
            const auto gap = static_cast<unsigned char>(*p++);
            Id doc = next + gap;
            if (gap == 255) {
                check(size_t(stop - p) >= sizeof(Doc));
                doc = read<Doc>(p);
                p += sizeof(Doc);
            }
            check(doc >= next && doc < n);
            next = doc + 1;
            if (constant) scratch.add(doc, single);
            else {
                const auto factor = read<double>(scales + 8ULL * doc);
                check(factor > 0 && factor < 4);
                scratch.add(doc, float(weight * factor));
            }
        }
        check(size_t(stop - p) >= (sizeof(Doc) + sizeof(float)) * uint64_t(t.other));
        const auto weights = p + sizeof(Doc) * t.other;
        for (Id j = 0; j < t.other; ++j) {
            const auto doc = read<Doc>(p + sizeof(Doc) * j);
            const auto value = read<float>(weights + 4ULL * j);
            check(doc < n && value > 0 && std::isfinite(value));
            scratch.add(doc, value);
        }
    }

    void add(Posting t) {
        if (t.position && seen.insert(t.position).second) {
            if (seen.size() == 1) scratch.reset(n);
            if (t.family >= 3 || t.singles + t.other + scratch.touched.size() > n / 32)
                scratch.sparse = false;
            if (t.family == 4) {
                const auto value = read<float>(t.rows);
                check(value > 0 && std::isfinite(value));
                for (auto &score : scratch.scores) score += value;
            } else if (t.family == 3) {
                bool valid = true;
                for (Id j = 0; j < n; ++j) {
                    const auto value = read<float>(t.rows + 4ULL * j);
                    valid &= value >= 0 && std::isfinite(value);
                    scratch.scores[j] += value;
                }
                check(valid);
            } else if (n <= 65536) sparse<uint16_t>(t);
            else sparse<Id>(t);
        }
        if (previous.word && previous.count && t.word &&
            done.insert(key(previous.word, t.word)).second)
            bonus.push_back({previous, t.word,
                .375 * (std::max(1e-6, previous.idf) + std::max(1e-6, t.idf))});
        previous = t;
    }

    template<class Key>
    void packed_bonus(const char *p, Id count, uint64_t target, double value) {
        constexpr size_t stride = sizeof(Key) + sizeof(Id);
        const size_t blocks = (uint64_t(count) + block - 1) / block;
        const size_t remaining = data + terms - p;
        check(blocks * uint64_t(stride) <= remaining);
        // Seek to the block immediately before the first key above the target.
        size_t lo = 0, hi = blocks;
        while (lo < hi) {
            const auto mid = lo + (hi - lo) / 2;
            if (read<Key>(p + stride * mid) <= target) lo = mid + 1;
            else hi = mid;
        }
        for (size_t r = lo ? lo - 1 : 0; r < blocks; ++r) {
            const auto base = read<Key>(p + stride * r);
            if (base >= target + n) break;
            const auto at = read<Id>(p + stride * r + sizeof(Key));
            check(at >= blocks * stride && at < remaining);
            const auto width = static_cast<unsigned char>(p[at]);
            check(width < 8 * sizeof(Key));
            const auto len = std::min<size_t>(block, count - r * block);
            const auto low_bytes = (width * len + 7) / 8;
            check(at + 1ULL + low_bytes < remaining);
            const auto low = p + at + 1;
            const auto high = low + low_bytes;
            const uint64_t mask = (uint64_t{1} << width) - 1;
            Id i = 0;
            for (Id byte = 0; i < len; ++byte) {
                check(byte < 24 && at + 1ULL + low_bytes + byte < remaining);
                unsigned bits = static_cast<unsigned char>(high[byte]);
                while (bits) {
                    check(i < len);
                    const auto upper = 8 * byte + __builtin_ctz(bits) - i;
                    bits &= bits - 1;
                    const auto bit = width * i;
                    const auto src = low + bit / 8;
                    const auto available = size_t(data + terms - src);
                    uint64_t x = 0;
                    if (available >= 8) x = read<uint64_t>(src);
                    else std::memcpy(&x, src, available);
                    x >>= bit % 8;
                    if (width + bit % 8 > 64) {
                        check(available >= 9);
                        x |= uint64_t(static_cast<unsigned char>(src[8])) << (64 - bit % 8);
                    }
                    const auto v = uint64_t(base) + i + (uint64_t(upper) << width) + (x & mask);
                    if (v >= target + n) return;
                    if (v >= target) scratch.add(Id(v - target), value);
                    ++i;
                }
            }
        }
    }

    template<class Key> void apply(const Bonus &link) {
        const auto target = uint64_t(link.right - 1) * n;
        const auto count = link.left.count;
        const auto p = data + link.left.start;
        if ((flags & packed) && count >= threshold) {
            packed_bonus<Key>(p, count, target, link.value);
            return;
        }
        check(link.left.start + uint64_t(count) * sizeof(Key) <= terms);
        Id low = 0, high = count;
        while (low < high) {
            const auto mid = low + (high - low) / 2;
            if (read<Key>(p + sizeof(Key) * mid) < target) low = mid + 1;
            else high = mid;
        }
        for (; low < count; ++low) {
            const auto entry = read<Key>(p + sizeof(Key) * low);
            if (entry >= target + n) break;
            check(entry >= target);
            scratch.add(Id(entry - target), link.value);
        }
    }

    std::vector<Hit> run(PyObject *runs, Py_ssize_t k) {
        if (k <= 0 || !live) return {};
        Index::walk(*this, runs, true, false, [&](Posting t) { add(t); });
        if (seen.empty()) return {};
        for (const auto &link : bonus) {
            if (flags & wide_pairs) apply<uint64_t>(link);
            else apply<Id>(link);
        }
        return top_hits(scratch.scores, std::min<size_t>(k, live),
                        scratch.sparse ? &scratch.touched : nullptr);
    }
};

static PyObject *info(PyObject *, PyObject *args) {
    Py_buffer buffer;
    if (!PyArg_ParseTuple(args, "y*:mapped_info", &buffer)) return nullptr;
    PyObject *result = nullptr;
    try {
        const Layout layout(buffer);
        auto scratch = std::make_unique<Scratch>();
        Owned handle(PyCapsule_New(scratch.get(), scratch_name, free_scratch), Py_DecRef);
        if (handle) {
            scratch.release();
            result = Py_BuildValue("(IIIIIIO)", layout.flags, layout.n, layout.live, layout.pairs,
                                   layout.terms, layout.end, handle.get());
        }
    } catch (const std::bad_alloc &) {
        PyErr_NoMemory();
    } catch (const std::exception &e) {
        PyErr_SetString(PyExc_ValueError, e.what());
    }
    PyBuffer_Release(&buffer);
    return result;
}

static PyObject *rank(PyObject *, PyObject *args) {
    Py_buffer buffer;
    PyObject *runs, *handle;
    Py_ssize_t k;
    if (!PyArg_ParseTuple(args, "y*OO!n:mapped_rank", &buffer, &handle, &PyList_Type, &runs, &k))
        return nullptr;
    PyObject *result = nullptr;
    try {
        auto scratch = static_cast<Scratch *>(PyCapsule_GetPointer(handle, scratch_name));
        if (scratch) result = hit_list(Search(buffer, *scratch).run(runs, k));
    } catch (const std::bad_alloc &) {
        PyErr_NoMemory();
    } catch (const std::exception &e) {
        if (!PyErr_Occurred()) PyErr_SetString(PyExc_ValueError, e.what());
    }
    PyBuffer_Release(&buffer);
    return result;
}
} // namespace mapped
