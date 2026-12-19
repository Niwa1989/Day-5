// Учебная файловая БД. Формат совместим с версией на Python.
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>
#ifdef _WIN32
#define NOMINMAX
#include <windows.h>
#endif

namespace fs = std::filesystem;

class TinyDB {
    struct Location {
        std::uint64_t offset;
        std::uint32_t size;
        bool operator==(const Location& other) const {
            return offset == other.offset && size == other.size;
        }
    };
    using Index = std::unordered_map<std::string, Location>;
    fs::path path_;
    Index index_;
    inline static const std::string MAGIC = "TINYDB01";
    static constexpr std::uint32_t MAX_KEY = 1000000, MAX_VALUE = 64000000;

    static void validateUtf8(const std::string& text) {
        // Запрещены обрезанные последовательности, суррогаты и overlong-кодировки.
        for (std::size_t i = 0; i < text.size();) {
            auto first = static_cast<unsigned char>(text[i++]);
            if (first < 0x80) continue;
            unsigned count;
            std::uint32_t code, minimum;
            if (first >= 0xc2 && first <= 0xdf) {
                count = 1; code = first & 0x1f; minimum = 0x80;
            } else if (first >= 0xe0 && first <= 0xef) {
                count = 2; code = first & 0x0f; minimum = 0x800;
            } else if (first >= 0xf0 && first <= 0xf4) {
                count = 3; code = first & 7; minimum = 0x10000;
            } else throw std::runtime_error("Invalid UTF-8");
            if (count > text.size() - i) throw std::runtime_error("Truncated UTF-8");
            for (unsigned j = 0; j < count; ++j) {
                auto next = static_cast<unsigned char>(text[i++]);
                if ((next & 0xc0) != 0x80) throw std::runtime_error("Invalid UTF-8");
                code = (code << 6) | (next & 0x3f);
            }
            if (code < minimum || code > 0x10ffff || (code >= 0xd800 && code <= 0xdfff))
                throw std::runtime_error("Invalid UTF-8 code point");
        }
    }

    static void validateKey(const std::string& key) {
        if (key.empty() || key.size() > MAX_KEY)
            throw std::invalid_argument("Key must contain 1..1000000 UTF-8 bytes");
        validateUtf8(key);
    }

    static std::string readBytes(std::istream& in, std::uint32_t count) {
        std::string result(count, '\0');
        if (count) {
            in.read(result.data(), static_cast<std::streamsize>(count));
            if (in.gcount() != static_cast<std::streamsize>(count))
                throw std::runtime_error("Truncated record body");
        }
        return result;
    }

    static std::uint32_t readU32(std::istream& in) {
        std::uint32_t value = 0;
        for (unsigned i = 0; i < 4; ++i) {
            int byte = in.get();
            if (byte == std::char_traits<char>::eof())
                throw std::runtime_error("Truncated record header");
            value |= static_cast<std::uint32_t>(byte) << (8 * i);
        }
        return value;
    }

    static void writeU32(std::ostream& out, std::uint32_t value) {
        for (unsigned i = 0; i < 4; ++i)
            out.put(static_cast<char>((value >> (8 * i)) & 255));
    }

    static Location writeRecord(std::ostream& out, const std::string& key,
                                const std::string& value, bool deleted) {
        writeU32(out, static_cast<std::uint32_t>(key.size()));
        writeU32(out, static_cast<std::uint32_t>(value.size()));
        out.put(deleted ? 1 : 0);
        out.write(key.data(), static_cast<std::streamsize>(key.size()));
        auto position = out.tellp();
        if (position == std::streampos(-1)) throw std::runtime_error("Write failed");
        out.write(value.data(), static_cast<std::streamsize>(value.size()));
        if (!out) throw std::runtime_error("Write failed");
        return {static_cast<std::uint64_t>(position), static_cast<std::uint32_t>(value.size())};
    }

    Index scan() const {
        Index fresh;
        std::ifstream in(path_, std::ios::binary);
        if (!in) throw std::runtime_error("Cannot open database");
        const auto end = fs::file_size(path_);
        if (readBytes(in, 8) != MAGIC) throw std::runtime_error("Invalid TinyDB header");
        std::uint64_t position = 8;
        while (position < end) {
            if (end - position < 9) throw std::runtime_error("Truncated record header");
            const auto keySize = readU32(in), valueSize = readU32(in);
            const int deleted = in.get();
            if (keySize == 0 || keySize > MAX_KEY || valueSize > MAX_VALUE)
                throw std::runtime_error("Invalid record length");
            if ((deleted != 0 && deleted != 1) || (deleted == 1 && valueSize != 0))
                throw std::runtime_error("Invalid deletion flag or tombstone");
            position += 9;
            if (static_cast<std::uint64_t>(keySize) + valueSize > end - position)
                throw std::runtime_error("Truncated record body");
            auto key = readBytes(in, keySize);
            validateUtf8(key);
            const auto offset = position + keySize;
            validateUtf8(readBytes(in, valueSize));
            if (deleted) fresh.erase(key);
            else fresh[key] = {offset, valueSize};
            position = offset + valueSize;
        }
        return fresh;
    }

    void append(const std::string& key, const std::string& value, bool deleted) {
        validateKey(key);
        if (value.size() > MAX_VALUE) throw std::length_error("Value is too large");
        validateUtf8(value);
        std::ofstream out(path_, std::ios::binary | std::ios::app);
        if (!out) throw std::runtime_error("Cannot open database for append");
        auto location = writeRecord(out, key, value, deleted);
        out.flush();
        if (!out) throw std::runtime_error("Flush failed");
        out.close();
        if (!out) throw std::runtime_error("Close failed");
        if (deleted) index_.erase(key);
        else index_[key] = location;
    }

    static void replaceFile(const fs::path& temporary, const fs::path& target) {
#ifdef _WIN32
        // Замена без предварительного удаления исходной базы.
        if (!MoveFileExW(temporary.c_str(), target.c_str(),
                         MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH))
            throw std::runtime_error("Cannot replace database, Windows error " +
                                     std::to_string(GetLastError()));
#else
        fs::rename(temporary, target);
#endif
    }

public:
    explicit TinyDB(fs::path filename) : path_(std::move(filename)) {
        if (!fs::exists(path_) || fs::file_size(path_) == 0) {
            std::ofstream out(path_, std::ios::binary);
            if (!out) throw std::runtime_error("Cannot create database");
            out.write(MAGIC.data(), 8);
            out.close();
            if (!out) throw std::runtime_error("Cannot write database header");
        }
        rebuildIndex();
    }

    void rebuildIndex() { index_ = scan(); }
    bool check() const { return index_ == scan(); }
    const fs::path& path() const { return path_; }
    void put(const std::string& key, const std::string& value) { append(key, value, false); }

    bool get(const std::string& key, std::string& result) const {
        validateKey(key);
        const auto found = index_.find(key);
        if (found == index_.end()) return false;
        std::ifstream in(path_, std::ios::binary);
        if (!in) throw std::runtime_error("Cannot open database");
        in.seekg(static_cast<std::streamoff>(found->second.offset));
        if (!in) throw std::runtime_error("Seek failed");
        result = readBytes(in, found->second.size);
        validateUtf8(result);
        return true;
    }

    bool erase(const std::string& key) {
        validateKey(key);
        if (index_.find(key) == index_.end()) return false;
        append(key, "", true);
        return true;
    }

    void printAll() const {
        for (const auto& pair : index_) {
            std::string value;
            get(pair.first, value);
            std::cout << pair.first << " => " << value << '\n';
        }
    }

    void compact() {
        if (!check()) throw std::runtime_error("Index differs from file; reopen database");
        // Временный файл находится рядом с базой для замены в той же файловой системе.
        auto temporary = path_;
        temporary += "." + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()) + ".tmp";
        if (fs::exists(temporary)) throw std::runtime_error("Temporary file already exists");
        try {
            Index fresh;
            std::ofstream out(temporary, std::ios::binary);
            if (!out) throw std::runtime_error("Cannot create temporary file");
            out.write(MAGIC.data(), 8);
            for (const auto& pair : index_) {
                std::string value;
                get(pair.first, value);
                fresh[pair.first] = writeRecord(out, pair.first, value, false);
            }
            out.flush();
            if (!out) throw std::runtime_error("Compaction flush failed");
            out.close();
            if (!out) throw std::runtime_error("Compaction close failed");
            replaceFile(temporary, path_);
            index_.swap(fresh);
        } catch (...) {
            std::error_code ignored;
            fs::remove(temporary, ignored);
            throw;
        }
    }
};

static void execute(TinyDB& db, const std::vector<std::string>& args) {
    if (args.empty()) throw std::invalid_argument("Missing command");
    const auto& command = args[0];
    const std::unordered_map<std::string, std::size_t> counts = {
        {"put", 3}, {"get", 2}, {"delete", 2}, {"list", 1},
        {"check", 1}, {"compact", 1}, {"demo", 1}};
    const auto found = counts.find(command);
    if (found == counts.end() || args.size() != found->second)
        throw std::invalid_argument("Commands: put KEY VALUE | get KEY | delete KEY | list | check | compact | demo");
    if (command == "put") {
        db.put(args[1], args[2]);
        std::cout << "OK\n";
    } else if (command == "get") {
        std::string value;
        std::cout << (db.get(args[1], value) ? value : "NOT FOUND") << '\n';
    } else if (command == "delete") {
        std::cout << (db.erase(args[1]) ? "DELETED" : "NOT FOUND") << '\n';
    } else if (command == "list") db.printAll();
    else if (command == "check") {
        if (!db.check()) throw std::runtime_error("Index differs from file");
        std::cout << "OK\n";
    } else if (command == "compact") {
        auto before = fs::file_size(db.path());
        db.compact();
        std::cout << "COMPACT " << before << " -> " << fs::file_size(db.path()) << " bytes\n";
    } else if (command == "demo") {
        db.put("student:101", "Anna;Group=IT-31");
        db.put("student:102", "Boris;Group=IT-31");
        db.put("student:101", "Anna;Group=IT-32");
        std::string value;
        db.get("student:101", value);
        std::cout << "101 = " << value << "\nDelete 102: " << db.erase("student:102") << '\n';
        execute(db, {"check"});
        execute(db, {"compact"});
        execute(db, {"list"});
    }
}

static int run(int argc, char* argv[]) {
#ifdef _WIN32
    SetConsoleCP(CP_UTF8);
    SetConsoleOutputCP(CP_UTF8);
#endif
    try {
        fs::path filename = "students.tdb";
        int first = 1;
        if (argc > 1 && std::string(argv[1]) == "--file") {
            if (argc < 3) throw std::invalid_argument("--file requires a path");
            filename = fs::u8path(argv[2]);
            first = 3;
        }
        if (first < argc && std::string(argv[first]) == "--help") {
            std::cout << "tinydb [--file FILE] [put KEY VALUE|get KEY|delete KEY|list|check|compact|demo]\n";
            return 0;
        }
        TinyDB db(filename);
        if (first < argc) {
            execute(db, std::vector<std::string>(argv + first, argv + argc));
            return 0;
        }
        std::cout << "TinyDB | put KEY VALUE | get KEY | delete KEY | list | check | compact | demo | exit\n"
                  << "Строки с пробелами заключайте в двойные кавычки. База: " << filename.u8string() << '\n';
        std::string line;
        while (std::cout << "tinydb> " && std::getline(std::cin, line)) {
            if (line == "exit") break;
            std::istringstream input(line);
            std::vector<std::string> args;
            std::string word;
            while (input >> std::quoted(word)) args.push_back(word);
            if (args.empty()) continue;
            try {
                if (!input.eof()) throw std::invalid_argument("Invalid quotes");
                execute(db, args);
            } catch (const std::exception& error) {
                std::cerr << "Error: " << error.what() << '\n';
            }
        }
    } catch (const std::exception& error) {
        std::cerr << "TinyDB error: " << error.what() << '\n';
        return 1;
    }
    return 0;
}

#ifdef _WIN32
int wmain(int argc, wchar_t* wide[]) {
    std::vector<std::string> utf8;
    for (int i = 0; i < argc; ++i) {
        int size = WideCharToMultiByte(CP_UTF8, 0, wide[i], -1, nullptr, 0, nullptr, nullptr);
        if (size == 0) return 1;
        std::string text(static_cast<std::size_t>(size), '\0');
        if (!WideCharToMultiByte(CP_UTF8, 0, wide[i], -1, text.data(), size, nullptr, nullptr))
            return 1;
        text.pop_back();
        utf8.push_back(std::move(text));
    }
    std::vector<char*> args;
    for (auto& text : utf8) args.push_back(text.data());
    return run(argc, args.data());
}
#else
int main(int argc, char* argv[]) { return run(argc, argv); }
#endif
