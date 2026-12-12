from .models import Category, MajorCategory


def category_filter_state(request, company_ids=None):
    major_id = request.GET.get("major_category", "").strip()
    family_id = (
        request.GET.get("category", "").strip()
        or request.GET.get("family_category", "").strip()
    )
    major_qs = MajorCategory._base_manager.filter(is_active=True)
    family_qs = Category._base_manager.filter(is_active=True)
    if company_ids is not None:
        major_qs = major_qs.filter(company_id__in=set(company_ids))
        family_qs = family_qs.filter(company_id__in=set(company_ids))
    major = (
        major_qs.filter(pk=major_id).first()
        if major_id.isdecimal()
        else None
    )
    family = (
        family_qs.filter(pk=family_id).first()
        if family_id.isdecimal()
        else None
    )
    valid = (
        (not major_id or major is not None)
        and (not family_id or family is not None)
        and not (
            major is not None
            and family is not None
            and family.major_category_id != major.pk
        )
    )
    return {
        "major": major,
        "family": family,
        "major_id": str(major.pk) if major else "",
        "family_id": str(family.pk) if family else "",
        "valid": valid,
        "active": bool(major_id or family_id),
        "major_categories": major_qs,
        "family_categories": family_qs,
    }


def filter_products_by_category(products, state):
    if not state["valid"]:
        return products.none()
    if state["major"]:
        products = products.filter(category__major_category=state["major"])
    if state["family"]:
        products = products.filter(category=state["family"])
    return products


def product_matches_category(product, state):
    if not state["valid"]:
        return False
    if (state["major"] or state["family"]) and product.category_id is None:
        return False
    if state["major"] and product.category.major_category_id != state["major"].pk:
        return False
    if state["family"] and product.category_id != state["family"].pk:
        return False
    return True
