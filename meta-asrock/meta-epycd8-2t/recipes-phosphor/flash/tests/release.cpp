// SPDX-License-Identifier: Apache-2.0
#include "epycd8-release.hpp"

#include <cassert>
#include <filesystem>
#include <string>
#include <string_view>

using namespace std::string_view_literals;

int main(int argc, char** argv)
{
    assert(argc == 5);
    const std::filesystem::path current = argv[1];
    const std::filesystem::path manifest = argv[2];
    const std::string requested = argv[3];
    const bool expected = argv[4] == "yes"sv;
    return epycd8::allowUpdate(current, manifest, requested) == expected ? 0 : 1;
}
