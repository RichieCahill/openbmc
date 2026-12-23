// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <array>
#include <charconv>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <optional>
#include <string>
#include <string_view>

namespace epycd8
{

using Release = std::array<std::uint32_t, 3>;

// Require the same unquoted, unsigned decimal triplet in both files.
// from_chars checks the target width on ARM and on the build host.
inline std::optional<Release> parseRelease(std::string_view value)
{
    Release release{};
    for (std::size_t i = 0; i < release.size(); ++i)
    {
        const auto end = value.find('.');
        const bool last = i + 1 == release.size();
        if (last != (end == std::string_view::npos))
        {
            return std::nullopt;
        }
        const auto part = value.substr(0, end);
        if (part.empty() || (part.size() > 1 && part.front() == '0'))
        {
            return std::nullopt;
        }
        const auto* next = part.data() + part.size();
        const auto [ptr, ec] = std::from_chars(part.data(), next, release[i]);
        if (ec != std::errc{} || ptr != next)
        {
            return std::nullopt;
        }
        if (!last)
        {
            value.remove_prefix(end + 1);
        }
    }
    return release;
}

// Do not use the first value of a duplicate field or a partial file after
// an I/O error. The Yocto release file and MANIFEST each have one key.
inline std::optional<Release> readRelease(const std::filesystem::path& path,
                                          std::string_view key)
{
    std::ifstream input(path);
    std::optional<Release> release;
    std::string line;
    while (std::getline(input, line))
    {
        if (!line.starts_with(key))
        {
            continue;
        }
        if (release)
        {
            return std::nullopt;
        }
        release = parseRelease(std::string_view(line).substr(key.size()));
        if (!release)
        {
            return std::nullopt;
        }
    }
    if (input.bad() || !input.eof())
    {
        return std::nullopt;
    }
    return release;
}

inline bool allowUpdate(const std::filesystem::path& runningFile,
                        const std::filesystem::path& manifest,
                        std::string_view requested)
{
    const auto running = readRelease(runningFile, "VERSION_ID=");
    const auto target = readRelease(manifest, "version=");
    return running && target && *target > *running &&
           target == parseRelease(requested);
}

} // namespace epycd8
