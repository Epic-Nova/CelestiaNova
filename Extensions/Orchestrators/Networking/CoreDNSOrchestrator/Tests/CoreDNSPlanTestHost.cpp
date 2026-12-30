#include "CoreDNSPlan.h"

#include <iostream>
#include <string_view>

int main(int count, char* arguments[]) {
    try {
        if (count == 3 && std::string_view(arguments[1]) == "plan") {
            std::cout << NovaCoreDNS::RenderPlan(NovaCoreDNS::ReadPlan(arguments[2])).dump() << '\n';
#ifndef _WIN32
        } else if (count == 5 && std::string_view(arguments[1]) == "replica") {
            std::cout << NovaCoreDNS::ApplyReplica(arguments[2], NovaCoreDNS::ReadPlan(arguments[3]), NovaCoreDNS::ParseRevision(arguments[4])) << '\n';
        } else if (count == 4 && std::string_view(arguments[1]) == "show") {
            std::cout << NovaCoreDNS::Show(arguments[2], arguments[3]).dump() << '\n';
        } else if (count == 5 && std::string_view(arguments[1]) == "change") {
            std::cout << NovaCoreDNS::Change(arguments[2], arguments[3], NovaCoreDNS::ParseRevision(arguments[4])) << '\n';
#endif
        } else if (count == 5 && std::string_view(arguments[1]) == "apply") {
            std::cout << NovaCoreDNS::Apply(arguments[2], NovaCoreDNS::ReadPlan(arguments[3]), NovaCoreDNS::ParseRevision(arguments[4])) << '\n';
        } else if (count == 5 && std::string_view(arguments[1]) == "rollback") {
            std::cout << NovaCoreDNS::Rollback(arguments[2], NovaCoreDNS::ParseRevision(arguments[3]), NovaCoreDNS::ParseRevision(arguments[4])) << '\n';
        } else {
            return 2;
        }
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
